#include "marketlab/order_book.hpp"
#include "marketlab/reference_matcher.hpp"
#include "marketlab/workload_generator.hpp"
#include "marketlab/serializer.hpp"
#include <iostream>

using namespace marketlab;

int main() {
    for (uint64_t seed = 1; seed <= 12; ++seed) {
        WorkloadConfig config;
        config.seed = seed;
        config.count = 5000;
        config.max_random_walk_step = 0;
        config.max_price_offset_ticks = seed % 2 ? 8000 : 20;
        config.inject_anomalies = true;
        auto commands = WorkloadGenerator(config).generate();
        OrderBook tree;
        LadderOrderBook ladder;
        ReferenceMatcher reference;
        for (const auto& command : commands) {
            auto a = tree.process(command), b = ladder.process(command), c = reference.process(command);
            if (a.size() != b.size() || a.size() != c.size()) return 1;
            for (size_t i = 0; i < a.size(); ++i) {
                if (Serializer::to_json(a[i]) != Serializer::to_json(b[i]) ||
                    Serializer::to_json(a[i]) != Serializer::to_json(c[i])) {
                    std::cerr << "Event mismatch at seed " << seed << '\n';
                    return 1;
                }
            }
            if (tree.get_snapshot() != ladder.get_snapshot() || tree.get_snapshot() != reference.get_snapshot()) return 1;
        }
        ladder.reset();
        if (ladder.order_count() || !ladder.bids().empty() || !ladder.asks().empty()) return 1;
    }
    LadderOrderBook ladder;
    auto before = ladder.get_snapshot();
    try {
        (void)ladder.process(NewOrderCommand{1, 1, Side::Buy, OrderType::Limit, 20001, 1, TimeInForce::GTC});
        return 1;
    } catch (const std::out_of_range&) {}
    if (ladder.get_snapshot() != before) return 1;
    // Bitmap boundaries, including its partial last word.
    for (Price price : {1, 64, 65, 19999, 20000}) {
        ladder.reset();
        (void)ladder.process(NewOrderCommand{1, 1, Side::Buy, OrderType::Limit, price, 1, TimeInForce::GTC});
        if (ladder.best_bid() != price) return 1;
        (void)ladder.process(CancelOrderCommand{2, 1});
        if (ladder.best_bid()) return 1;
    }
    std::cout << "Map, bitmap ladder and reference matcher agree on 60000 commands\n";
}
