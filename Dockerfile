FROM python:3.13-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends g++ cmake ninja-build git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN cmake -S . -B /tmp/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DMARKETLAB_STATIC=OFF \
    && cmake --build /tmp/build -j2 \
    && ctest --test-dir /tmp/build --output-on-failure

FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY python ./python
RUN pip install --no-cache-dir '.[api,streaming,capture,export]'
COPY --from=build /tmp/build/marketlab /usr/local/bin/marketlab
COPY data/fixtures ./data/fixtures
COPY infra ./infra
ENV MARKETLAB_BIN=/usr/local/bin/marketlab MARKETLAB_RUNS=/app/runs PYTHONUNBUFFERED=1
RUN useradd --create-home marketlab && mkdir /app/runs && chown marketlab:marketlab /app/runs
USER marketlab
EXPOSE 8000
CMD ["uvicorn", "marketlab.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
