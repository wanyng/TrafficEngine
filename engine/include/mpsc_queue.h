// engine/include/mpsc_queue.h
//
// 多生产者单消费者队列 (mutex + condvar)。
// 用于 Worker/Model → Writer 的结果汇集。
#pragma once

#include <mutex>
#include <condition_variable>
#include <deque>
#include <vector>
#include <cstddef>

template <typename T>
class MPSCQueue {
public:
    explicit MPSCQueue(size_t max_size = 0) : max_size_(max_size) {}

    // 生产者调用。队列满时返回 false（不阻塞）。max_size_==0 表示无上限。
    bool try_push(T&& item) {
        std::lock_guard<std::mutex> lk(mu_);
        if (max_size_ > 0 && q_.size() >= max_size_) return false;
        q_.push_back(std::move(item));
        cv_.notify_one();
        return true;
    }

    // 生产者调用。队列满时阻塞等待。
    void push(T&& item) {
        std::unique_lock<std::mutex> lk(mu_);
        if (max_size_ > 0) {
            cv_full_.wait(lk, [&] { return q_.size() < max_size_ || done_; });
        }
        if (done_) return;
        q_.push_back(std::move(item));
        cv_.notify_one();
    }

    // 消费者调用。阻塞等待至少 1 个元素或 done。
    // 返回 false 表示队列已关闭且为空。
    bool wait_pop(T& out) {
        std::unique_lock<std::mutex> lk(mu_);
        cv_.wait(lk, [&] { return !q_.empty() || done_; });
        if (q_.empty()) return false;
        out = std::move(q_.front());
        q_.pop_front();
        if (max_size_ > 0) cv_full_.notify_one();
        return true;
    }

    // 消费者调用。带超时等待; 返回: 1=取到元素, 0=超时(队列空), -1=关闭且空。
    template <typename Rep, typename Period>
    int wait_pop_for(T& out, const std::chrono::duration<Rep, Period>& timeout) {
        std::unique_lock<std::mutex> lk(mu_);
        if (!cv_.wait_for(lk, timeout, [&] { return !q_.empty() || done_; })) {
            return 0;  // timeout
        }
        if (q_.empty()) return -1;  // closed
        out = std::move(q_.front());
        q_.pop_front();
        if (max_size_ > 0) cv_full_.notify_one();
        return 1;
    }

    // 消费者调用。非阻塞批量取出，最多 max_batch 个。返回取出数量。
    size_t drain(std::vector<T>& out, size_t max_batch = 256) {
        std::lock_guard<std::mutex> lk(mu_);
        size_t n = std::min(q_.size(), max_batch);
        for (size_t i = 0; i < n; ++i) {
            out.push_back(std::move(q_.front()));
            q_.pop_front();
        }
        if (max_size_ > 0 && n > 0) cv_full_.notify_all();
        return n;
    }

    // 标记关闭，唤醒所有等待者。
    void close() {
        std::lock_guard<std::mutex> lk(mu_);
        done_ = true;
        cv_.notify_all();
        cv_full_.notify_all();
    }

    bool is_closed() const {
        std::lock_guard<std::mutex> lk(mu_);
        return done_ && q_.empty();
    }

    size_t size() const {
        std::lock_guard<std::mutex> lk(mu_);
        return q_.size();
    }

private:
    mutable std::mutex mu_;
    std::condition_variable cv_;
    std::condition_variable cv_full_;
    std::deque<T> q_;
    size_t max_size_ = 0;
    bool done_ = false;
};
