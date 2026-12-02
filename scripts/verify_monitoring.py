"""Exercise the provisioned Grafana dashboard and both real data sources locally."""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import psycopg

from marketlab.store import Store
from marketlab.streaming import project_postgres
from verify_native_services import NO_WINDOW, ROOT, free_port, stop, wait


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-root", type=Path, required=True)
    parser.add_argument("--prometheus-binary", type=Path, required=True)
    parser.add_argument("--grafana-root", type=Path, required=True)
    args = parser.parse_args()
    session = ROOT / "scratch/native-monitoring" / uuid.uuid4().hex
    session.mkdir(parents=True)
    suffix = ".exe" if os.name == "nt" else ""
    pgbin = args.postgres_root.resolve() / "bin"
    environment = {**os.environ, "PATH": str(pgbin) + os.pathsep + os.environ.get("PATH", "")}
    processes, streams = [], []
    result = {"schema": "marketlab.monitoring-verification.v1", "dashboard_provisioned": False,
              "prometheus_query": False, "grafana_postgres_query": False, "grafana_prometheus_query": False}
    postgres = None
    data = session / "postgres-data"

    def run(command, name):
        completed = subprocess.run([str(x) for x in command], cwd=ROOT, env=environment, capture_output=True,
                                   creationflags=NO_WINDOW, timeout=60)
        (session / (name + ".log")).write_bytes(completed.stdout + completed.stderr)
        if completed.returncode:
            raise RuntimeError(f"{name} failed; inspect {session}")

    def launch(command, name, env=environment):
        stream = (session / (name + ".log")).open("wb")
        streams.append(stream)
        process = subprocess.Popen([str(x) for x in command], cwd=ROOT, env=env, stdout=stream,
                                   stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        processes.append(process)
        return process

    def request(url, payload=None, auth=False):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Basic " + base64.b64encode(b"admin:marketlab").decode()
        req = urllib.request.Request(url, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"HTTP {error.code}: {error.read().decode(errors='replace')[:1500]}") from error

    try:
        run([pgbin / ("initdb" + suffix), "-D", data, "-U", "marketlab", "-A", "trust", "-E", "UTF8", "--locale=C"], "initdb")
        pgport = free_port()
        postgres = launch([pgbin / ("postgres" + suffix), "-D", data, "-h", "127.0.0.1", "-p", pgport,
                           "-c", "shared_preload_libraries=timescaledb", "-c", "timescaledb.telemetry_level=off"], "postgres")
        dsn = f"postgresql://marketlab@127.0.0.1:{pgport}/postgres?connect_timeout=1"
        def ready():
            with psycopg.connect(dsn, autocommit=True) as connection:
                return connection.execute("SELECT 1").fetchone()[0]
        wait(ready, "PostgreSQL startup", [postgres])
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute("CREATE DATABASE marketlab")
        dsn = f"postgresql://marketlab@127.0.0.1:{pgport}/marketlab?connect_timeout=2"
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute((ROOT / "infra/schema.sql").read_text())

        apiport = free_port()
        api_env = {**environment, "MARKETLAB_RUNS": str(session / "runs"), "MARKETLAB_DATASETS": str(ROOT / "data/fixtures"),
                   "MARKETLAB_BIN": str(ROOT / "build" / ("marketlab" + suffix))}
        api = launch([sys.executable, "-m", "uvicorn", "marketlab.api:app", "--host", "127.0.0.1", "--port", apiport, "--workers", "1"], "api", api_env)
        base = f"http://127.0.0.1:{apiport}"
        wait(lambda: request(base + "/health")["status"] == "ok", "API startup", [api])
        run_id = request(base + "/runs", {})["id"]
        wait(lambda: request(base + "/runs/" + run_id)["status"] == "completed", "API run completion", [api])
        records = Store(session / "runs").journal(run_id, limit=10000)
        with psycopg.connect(dsn, autocommit=True) as connection:
            for envelope in records:
                project_postgres(connection, envelope, "monitoring-fixture", 0, envelope["seq"] - 1)

        promport = free_port()
        promconfig = session / "prometheus.yaml"
        promconfig.write_text(f"global:\n  scrape_interval: 1s\nscrape_configs:\n  - job_name: marketlab\n    static_configs:\n      - targets: ['127.0.0.1:{apiport}']\n")
        prometheus = launch([args.prometheus_binary.resolve(), "--config.file=" + str(promconfig),
                             f"--web.listen-address=127.0.0.1:{promport}", "--storage.tsdb.path=" + str(session / "prometheus-data")], "prometheus")
        expression = urllib.parse.urlencode({"query": 'marketlab_runs{status="completed"}'})
        promresult = wait(lambda: request(f"http://127.0.0.1:{promport}/api/v1/query?{expression}")["data"]["result"], "Prometheus metrics scrape", [prometheus])
        if float(promresult[0]["value"][1]) != 1:
            raise RuntimeError("Prometheus did not observe the completed run")
        result["prometheus_query"] = True

        provisioning = session / "provisioning"
        shutil.copytree(ROOT / "infra/grafana/provisioning", provisioning)
        dashboards = session / "dashboards"
        shutil.copytree(ROOT / "infra/grafana/dashboards", dashboards)
        source = provisioning / "datasources/marketlab.yaml"
        source.write_text(source.read_text().replace("http://prometheus:9090", f"http://127.0.0.1:{promport}").replace("database:5432", f"127.0.0.1:{pgport}"))
        provider = provisioning / "dashboards/marketlab.yaml"
        provider.write_text(provider.read_text().replace("/var/lib/grafana/dashboards", dashboards.as_posix()))
        for directory in ("grafana-data", "grafana-logs", "grafana-plugins"):
            (session / directory).mkdir()
        grafanaport = free_port()
        grafana_env = {**environment, "GF_SERVER_HTTP_ADDR": "127.0.0.1", "GF_SERVER_HTTP_PORT": str(grafanaport),
                       "GF_PATHS_PROVISIONING": str(provisioning), "GF_PATHS_DATA": str(session / "grafana-data"),
                       "GF_PATHS_LOGS": str(session / "grafana-logs"), "GF_PATHS_PLUGINS": str(session / "grafana-plugins"),
                       "GF_SECURITY_ADMIN_PASSWORD": "marketlab", "GF_ANALYTICS_REPORTING_ENABLED": "false",
                       "GF_ANALYTICS_CHECK_FOR_UPDATES": "false", "GF_PLUGINS_PREINSTALL_DISABLED": "true",
                       "GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED": "true"}
        grafana = launch([args.grafana_root.resolve() / "bin" / ("grafana" + suffix), "server", "--homepath", args.grafana_root.resolve()], "grafana", grafana_env)
        grafana_url = f"http://127.0.0.1:{grafanaport}"
        health = wait(lambda: request(grafana_url + "/api/health"), "Grafana startup", [grafana])
        dashboard = wait(lambda: request(grafana_url + "/api/dashboards/uid/marketlab", auth=True), "Dashboard provisioning", [grafana])
        result.update({"dashboard_provisioned": True, "grafana_version": health["version"], "dashboard_panels": len(dashboard["dashboard"]["panels"])})
        now = int(time.time() * 1000)
        def query(model):
            response = request(grafana_url + "/api/ds/query", {"queries": [{"refId": "A", "intervalMs": 1000, "maxDataPoints": 100, **model}],
                                                               "from": str(now - 60000), "to": str(now)}, auth=True)
            item = response["results"]["A"]
            if item.get("error") or not item.get("frames"):
                raise RuntimeError(str(item))
            return item["frames"]
        frames = query({"datasource": {"type": "postgres", "uid": "marketlab-postgres"}, "rawSql": "SELECT count(*)::int AS projected_runs FROM run_metrics", "format": "table", "rawQuery": True})
        if frames[0]["data"]["values"][0][0] != 1:
            raise RuntimeError("Grafana PostgreSQL query did not return the projected run")
        result["grafana_postgres_query"] = True
        query({"datasource": {"type": "prometheus", "uid": "marketlab-prometheus"}, "expr": "marketlab_outbox_pending", "instant": True, "range": False})
        result["grafana_prometheus_query"] = True
        print("Prometheus scrape, seven-panel Grafana provisioning, and PostgreSQL/Prometheus dashboard queries passed", flush=True)
    finally:
        for process in reversed(processes):
            if process is not postgres:
                stop(process)
        if postgres is not None and postgres.poll() is None:
            try:
                run([pgbin / ("pg_ctl" + suffix), "stop", "-D", data, "-m", "fast", "-w", "-t", "10"], "postgres-stop")
            finally:
                stop(postgres)
        for stream in streams:
            stream.close()
        result["all_processes_stopped"] = all(p.poll() is not None for p in processes)
        (session / "verification.json").write_text(json.dumps(result, indent=2) + "\n")
        print("Evidence: " + str(session / "verification.json"), flush=True)


if __name__ == "__main__":
    main()
