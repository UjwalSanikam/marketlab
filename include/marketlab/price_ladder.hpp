#pragma once

#include <bit>
#include <cstdint>
#include <functional>
#include <optional>
#include <stdexcept>
#include <type_traits>
#include <utility>
#include <vector>
#include <memory_resource>

namespace marketlab {

// Bounded price-level storage. A bitmap skips empty levels; FIFO order nodes remain lists.
// Supported integer prices are [1, 20000]. Out-of-range access throws before mutation.
template<class Compare>
class FlatPriceLevels {
    using Value = std::pair<const Price, PriceLevel>;
    static constexpr size_t capacity = 20000;
    static constexpr bool descending = std::is_same_v<Compare, std::greater<Price>>;
    // Recycle FIFO nodes from a preallocated arena. Exhaustion throws; there is no heap fallback.
    std::vector<std::byte> order_memory_ = std::vector<std::byte>(8 * 1024 * 1024);
    std::pmr::monotonic_buffer_resource arena_{order_memory_.data(), order_memory_.size(), std::pmr::null_memory_resource()};
    std::pmr::unsynchronized_pool_resource pool_{{1024, 256}, &arena_};
    std::vector<std::optional<Value>> slots_{capacity};
    std::vector<uint64_t> occupied_ = std::vector<uint64_t>((capacity + 63) / 64, 0);
    size_t count_{0};

    size_t next(size_t index) const noexcept {
        if (index >= capacity) return capacity;
        if constexpr (descending) {
            size_t block = index / 64;
            uint64_t bits = occupied_[block] & (UINT64_MAX >> (63 - index % 64));
            while (!bits) {
                if (block == 0) return capacity;
                bits = occupied_[--block];
            }
            return block * 64 + (63 - std::countl_zero(bits));
        } else {
            size_t block = index / 64;
            uint64_t bits = occupied_[block] & (UINT64_MAX << (index % 64));
            while (!bits) {
                if (++block == occupied_.size()) return capacity;
                bits = occupied_[block];
            }
            return block * 64 + std::countr_zero(bits);
        }
    }

public:
    template<bool Const> class Iterator {
        using Owner = std::conditional_t<Const, const FlatPriceLevels, FlatPriceLevels>;
        Owner* owner_;
        size_t index_;
        friend class FlatPriceLevels;
        Iterator(Owner* owner, size_t index) : owner_(owner), index_(index) {}
    public:
        auto& operator*() const { return *owner_->slots_[index_]; }
        auto* operator->() const { return &**this; }
        Iterator& operator++() {
            if constexpr (descending) index_ = index_ == 0 ? capacity : owner_->next(index_ - 1);
            else index_ = owner_->next(index_ + 1);
            return *this;
        }
        bool operator==(const Iterator&) const = default;
    };
    using iterator = Iterator<false>;
    using const_iterator = Iterator<true>;

    static bool supports(Price price) noexcept { return price >= 1 && price <= static_cast<Price>(capacity); }
    size_t size() const noexcept { return count_; }
    bool empty() const noexcept { return count_ == 0; }
    iterator begin() noexcept { return {this, next(descending ? capacity - 1 : 0)}; }
    iterator end() noexcept { return {this, capacity}; }
    const_iterator begin() const noexcept { return {this, next(descending ? capacity - 1 : 0)}; }
    const_iterator end() const noexcept { return {this, capacity}; }
    iterator find(Price p) noexcept { return {this, supports(p) && slots_[p - 1] ? static_cast<size_t>(p - 1) : capacity}; }
    const_iterator find(Price p) const noexcept { return {this, supports(p) && slots_[p - 1] ? static_cast<size_t>(p - 1) : capacity}; }
    PriceLevel& operator[](Price price) {
        if (!supports(price)) throw std::out_of_range("Ladder supports integer prices 1..20000");
        size_t index = static_cast<size_t>(price - 1);
        if (!slots_[index]) {
            slots_[index].emplace(price, PriceLevel{&pool_});
            occupied_[index / 64] |= uint64_t{1} << (index % 64);
            ++count_;
        }
        return slots_[index]->second;
    }
    void erase(iterator it) {
        slots_[it.index_].reset();
        occupied_[it.index_ / 64] &= ~(uint64_t{1} << (it.index_ % 64));
        --count_;
    }
    void clear() {
        for (auto& value : slots_) value.reset();
        std::fill(occupied_.begin(), occupied_.end(), 0);
        count_ = 0;
    }
    size_t storage_bytes() const noexcept {
        return slots_.capacity() * sizeof(slots_[0]) + occupied_.capacity() * sizeof(uint64_t) + order_memory_.capacity();
    }
};

} // namespace marketlab
