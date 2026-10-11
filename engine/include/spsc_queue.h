// engine/include/spsc_queue.h
//
// 固定容量、无锁 SPSC (单生产者单消费者) ring buffer。
// 用于 Capture 线程 → Worker 线程的包分发。
#pragma once

#include <atomic>
#include <cstddef>
#include <new>

template <typename T>
class SPSCQueue {
public:
    explicit SPSCQueue(size_t capacity)
        : cap_(next_pow2(capacity)),
          mask_(cap_ - 1),
          buf_(static_cast<T*>(::operator new(sizeof(T) * cap_))) {}

    ~SPSCQueue() {
        while (head_ != tail_.load(std::memory_order_acquire)) {
            buf_[head_ & mask_].~T();
            ++head_;
        }
        ::operator delete(buf_);
    }

    SPSCQueue(const SPSCQueue&) = delete;
    SPSCQueue& operator=(const SPSCQueue&) = delete;

    // 生产者调用。成功返回 true；队列满返回 false（不阻塞）。
    template <typename... Args>
    bool try_push(Args&&... args) {
        size_t t = tail_.load(std::memory_order_relaxed);
        if (t - head_cached_ >= cap_) {
            head_cached_ = head_.load(std::memory_order_acquire);
            if (t - head_cached_ >= cap_) return false;
        }
        new (&buf_[t & mask_]) T(std::forward<Args>(args)...);
        tail_.store(t + 1, std::memory_order_release);
        return true;
    }

    // 消费者调用。成功返回 true 并将元素 move 到 out；队列空返回 false。
    bool try_pop(T& out) {
        size_t h = head_.load(std::memory_order_relaxed);
        if (h >= tail_cached_) {
            tail_cached_ = tail_.load(std::memory_order_acquire);
            if (h >= tail_cached_) return false;
        }
        out = std::move(buf_[h & mask_]);
        buf_[h & mask_].~T();
        head_.store(h + 1, std::memory_order_release);
        return true;
    }

    size_t capacity() const { return cap_; }

private:
    static size_t next_pow2(size_t v) {
        v--;
        v |= v >> 1; v |= v >> 2; v |= v >> 4;
        v |= v >> 8; v |= v >> 16; v |= v >> 32;
        return v + 1;
    }

    const size_t cap_;
    const size_t mask_;
    T* buf_;

    alignas(64) std::atomic<size_t> head_{0};
    size_t tail_cached_ = 0;  // consumer 缓存的 tail

    alignas(64) std::atomic<size_t> tail_{0};
    size_t head_cached_ = 0;  // producer 缓存的 head
};
