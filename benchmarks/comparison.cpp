#include "marketlab/order_book.hpp"
#include "marketlab/serializer.hpp"
#include "marketlab/sha256.hpp"
#include "marketlab/workload_generator.hpp"
#include <algorithm>
#include <chrono>
#include <iostream>
#include <numeric>
#include <stdexcept>

using namespace marketlab;
using Clock = std::chrono::steady_clock;

uint64_t percentile(std::vector<uint64_t> values, double fraction) {
    std::sort(values.begin(), values.end());
    return values[std::min(values.size() - 1, static_cast<size_t>(fraction * (values.size() - 1)))];
}

template<class Book>
std::string measure(const std::vector<Command>& commands, const std::string& name, uint64_t interval_ns) {
    // Warm a separate instance; measurement starts with an empty book for output parity.
    {
        Book warmup;
        std::vector<Event> events;
        for (size_t i = 0; i < std::min<size_t>(commands.size(), 2000); ++i) {
            events.clear();
            warmup.process(commands[i], events);
        }
    }
    Book book;
    std::vector<Event> events;
    events.reserve(128);
    std::vector<uint64_t> service, latency, lateness;
    service.reserve(commands.size()); latency.reserve(commands.size()); lateness.reserve(commands.size());
    auto start = Clock::now();
    for (size_t i = 0; i < commands.size(); ++i) {
        auto arrival = start + std::chrono::nanoseconds(i * interval_ns);
        while (interval_ns && Clock::now() < arrival) {}
        auto before = Clock::now();
        events.clear();
        book.process(commands[i], events);
        auto after = Clock::now();
        service.push_back(std::chrono::duration_cast<std::chrono::nanoseconds>(after - before).count());
        latency.push_back(std::chrono::duration_cast<std::chrono::nanoseconds>(after - (interval_ns ? arrival : before)).count());
        lateness.push_back(interval_ns ? std::chrono::duration_cast<std::chrono::nanoseconds>(before - arrival).count() : 0);
    }
    auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count();
    // Untimed output verification includes every event, not just the terminal book.
    Book verification;
    std::string output;
    for (const auto& command : commands) {
        events.clear(); verification.process(command, events);
        for (const auto& event : events) output += Serializer::to_json(event) + "\n";
    }
    const auto hash = Sha256::hash_string(output);
    size_t storage = 0;
    if constexpr (requires { book.bids().storage_bytes(); }) storage = book.bids().storage_bytes() + book.asks().storage_bytes();
    std::cout << "{\"engine\":\"" << name << "\",\"commands\":" << commands.size()
              << ",\"elapsed_ns\":" << elapsed << ",\"commands_per_second\":" << commands.size() * 1e9 / elapsed
              << ",\"service_p50_ns\":" << percentile(service, .50) << ",\"service_p95_ns\":" << percentile(service, .95)
              << ",\"service_p99_ns\":" << percentile(service, .99) << ",\"service_p999_ns\":" << percentile(service, .999)
              << ",\"latency_p99_ns\":" << percentile(latency, .99) << ",\"generator_lateness_p99_ns\":" << percentile(lateness, .99)
              << ",\"offered_interval_ns\":" << interval_ns << ",\"fixed_level_storage_bytes\":" << storage
              << ",\"output_sha256\":\"" << hash << "\"}";
    return hash;
}

int main(int argc, char** argv) {
    try {
        size_t count = argc > 1 ? std::stoull(argv[1]) : 50000;
        uint64_t seed = argc > 2 ? std::stoull(argv[2]) : 42;
        uint64_t interval_ns = argc > 3 ? std::stoull(argv[3]) : 0;
        if (!count || count > 10000000 || interval_ns > 1000000000ULL) throw std::invalid_argument("Invalid count/arrival interval");
        std::cout << "{\"schema\":\"marketlab.benchmark.v1\",\"seed\":" << seed
                  << ",\"revision\":\"" << MARKETLAB_BUILD_REVISION << "\",\"compiler\":\"" << __VERSION__
                  << "\",\"scope\":\"single-thread in-memory matching; no network or durability\",\"workloads\":[";
        bool comma = false;
        for (std::string scenario : {"dense", "sparse", "deep", "cancel_heavy", "sweep_heavy"}) {
            WorkloadConfig config;
            config.count = count; config.seed = seed; config.max_random_walk_step = 0;
            config.max_price_offset_ticks = scenario == "sparse" ? 8000 : (scenario == "deep" ? 1000 : 25);
            if (scenario == "cancel_heavy") { config.limit_order_pct = 45; config.market_order_pct = 5; config.cancel_pct = 50; }
            if (scenario == "sweep_heavy") { config.limit_order_pct = 40; config.market_order_pct = 40; config.cancel_pct = 20; }
            auto commands = WorkloadGenerator(config).generate();
            std::string input;
            for (const auto& command : commands) input += Serializer::to_json(command) + "\n";
            if (comma) std::cout << ',';
            comma = true;
            std::cout << "{\"name\":\"" << scenario << "\",\"input_sha256\":\"" << Sha256::hash_string(input) << "\",\"repeats\":[";
            for (int repeat = 0; repeat < 3; ++repeat) {
                if (repeat) std::cout << ',';
                std::cout << '[';
                std::string a, b;
                // Alternate engine order to reduce warm-cache/order bias.
                if (repeat % 2) { a = measure<LadderOrderBook>(commands, "ladder", interval_ns); std::cout << ','; b = measure<OrderBook>(commands, "map", interval_ns); }
                else { a = measure<OrderBook>(commands, "map", interval_ns); std::cout << ','; b = measure<LadderOrderBook>(commands, "ladder", interval_ns); }
                if (a != b) throw std::runtime_error("Engine event outputs differ");
                std::cout << ']';
            }
            std::cout << "]}";
        }
        std::cout << "]}\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
