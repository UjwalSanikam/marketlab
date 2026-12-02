#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "marketlab/backtest_engine.hpp"
#include <sstream>

namespace py = pybind11;
using namespace marketlab;

class PythonContext {
    IStrategyContext* context_;
public:
    explicit PythonContext(IStrategyContext& context) : context_(&context) {}
    void invalidate() { context_ = nullptr; }
    void submit_order(Side side, OrderType type, Price price, Quantity qty, TimeInForce tif) {
        if (!context_) throw std::logic_error("Context is only valid during a strategy callback");
        context_->submit_order(side, type, price, qty, tif);
    }
    void cancel_order(OrderId id) {
        if (!context_) throw std::logic_error("Context is only valid during a strategy callback");
        context_->cancel_order(id);
    }
};

class PythonStrategy : public IStrategy, public py::trampoline_self_life_support {
public:
    using IStrategy::IStrategy;
    template<class... Args>
    void call(const char* method, IStrategyContext& context, Args&&... args) {
        py::gil_scoped_acquire gil;
        auto proxy = std::make_shared<PythonContext>(context);
        auto override = py::get_override(static_cast<const IStrategy*>(this), method);
        if (!override) throw std::logic_error(std::string("Missing Python strategy method: ") + method);
        try { override(std::forward<Args>(args)..., proxy); }
        catch (...) { proxy->invalidate(); throw; }
        proxy->invalidate();
    }
    void on_start(SimTime now, IStrategyContext& context) override {
        call("on_start", context, now);
    }
    void on_market_data(SimTime now, const MarketObservation& observation, IStrategyContext& context) override {
        call("on_market_data", context, now, observation);
    }
    void on_execution_report(SimTime now, const ExecutionReport& report, IStrategyContext& context) override {
        call("on_execution_report", context, now, report);
    }
};

PYBIND11_MODULE(_native, module) {
    module.doc() = "MarketLab isolated strategy interface and deterministic backtest boundary";
    py::enum_<Side>(module, "Side").value("BUY", Side::Buy).value("SELL", Side::Sell);
    py::enum_<OrderType>(module, "OrderType").value("LIMIT", OrderType::Limit).value("MARKET", OrderType::Market);
    py::enum_<TimeInForce>(module, "TimeInForce").value("GTC", TimeInForce::GTC).value("IOC", TimeInForce::IOC);
    py::enum_<ExecutionReport::Type>(module, "ReportType")
        .value("ACCEPTED", ExecutionReport::Type::Accepted).value("REJECTED", ExecutionReport::Type::Rejected)
        .value("TRADE", ExecutionReport::Type::Trade).value("CANCELED", ExecutionReport::Type::Canceled);
    py::class_<MarketObservation>(module, "Observation")
        .def_readonly("timestamp", &MarketObservation::timestamp).def_readonly("best_bid", &MarketObservation::best_bid)
        .def_readonly("best_ask", &MarketObservation::best_ask).def_readonly("mid_price", &MarketObservation::mid_price)
        .def_readonly("last_trade_price", &MarketObservation::last_trade_price).def_readonly("last_trade_qty", &MarketObservation::last_trade_qty)
        .def_readonly("source_update_id", &MarketObservation::source_update_id);
    py::class_<ExecutionReport>(module, "Report")
        .def_readonly("type", &ExecutionReport::type).def_readonly("order_id", &ExecutionReport::order_id)
        .def_readonly("side", &ExecutionReport::side).def_readonly("price", &ExecutionReport::price)
        .def_readonly("quantity", &ExecutionReport::quantity).def_readonly("filled_quantity", &ExecutionReport::filled_quantity)
        .def_readonly("remaining_quantity", &ExecutionReport::remaining_quantity).def_readonly("reason", &ExecutionReport::reason);
    py::class_<PythonContext, std::shared_ptr<PythonContext>>(module, "Context")
        .def("submit_order", &PythonContext::submit_order).def("cancel_order", &PythonContext::cancel_order);
    py::class_<IStrategy, PythonStrategy, py::smart_holder>(module, "Strategy").def(py::init<>());
    py::class_<LatencyConfig>(module, "Latencies").def(py::init<>())
        .def_readwrite("market_data_delay", &LatencyConfig::market_data_delay).def_readwrite("strategy_delay", &LatencyConfig::strategy_delay)
        .def_readwrite("order_entry_delay", &LatencyConfig::order_entry_delay).def_readwrite("execution_report_delay", &LatencyConfig::execution_report_delay);
    py::class_<RiskLimits>(module, "RiskLimits").def(py::init<>())
        .def_readwrite("max_order_qty", &RiskLimits::max_order_qty).def_readwrite("max_order_notional", &RiskLimits::max_order_notional)
        .def_readwrite("max_inventory", &RiskLimits::max_inventory).def_readwrite("max_data_age_ns", &RiskLimits::max_data_age_ns);
    py::class_<BacktestConfig>(module, "Config").def(py::init<>())
        .def_readwrite("latencies", &BacktestConfig::latencies).def_readwrite("risk", &BacktestConfig::risk)
        .def_readwrite("starting_cash", &BacktestConfig::strategy_starting_cash).def_readwrite("starting_inventory", &BacktestConfig::strategy_starting_inventory)
        .def_readwrite("max_drawdown_limit", &BacktestConfig::max_drawdown_limit).def_readwrite("horizon_ns", &BacktestConfig::run_horizon_ns);
    py::class_<BacktestEngine>(module, "Engine").def(py::init<BacktestConfig>())
        .def("load_jsonl", [](BacktestEngine& engine, const std::string& input) {
            std::istringstream stream(input);
            engine.load_events(MarketDataNormalizer::read_normalized_stream(stream));
        })
        .def("set_strategy", &BacktestEngine::set_strategy)
        .def("run", [](BacktestEngine& engine) {
            auto report = engine.run();
            py::dict result;
            result["report"] = py::module_::import("json").attr("loads")(report.to_json());
            result["state"] = py::module_::import("json").attr("loads")(engine.get_state_content());
            result["fills_jsonl"] = engine.get_fills_content();
            return result;
        });
}
