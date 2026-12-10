#pragma once

#include "scheduler/inference_scheduler.hpp"

#include <algorithm>
#include <mutex>
#include <vector>

namespace citylens::vision {

// Admission budget in inference calls per wall-clock second, shared by live/realtime cameras.
class InferenceBudget {
public:
    using Clock = std::chrono::steady_clock;

    InferenceBudget(double total_fps, double floor_fps, std::size_t cameras)
        : extra_fps_(std::max(0.0, total_fps - floor_fps * cameras)),
          floor_period_(std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(1 / floor_fps))),
          next_reserve_(cameras) {}

    bool admit(std::size_t camera, InferenceMode mode, Clock::time_point now = Clock::now()) {
        const std::lock_guard lock(mutex_);
        const auto elapsed = std::chrono::duration<double>(now - updated_).count();
        if (elapsed > 0) {
            credit_ = std::min(2.0, credit_ + extra_fps_ * elapsed);
            updated_ = now;
        }
        auto& reserve = next_reserve_.at(camera);
        if (!reserve || now >= *reserve) {
            if (!reserve || now - *reserve >= floor_period_) {
                reserve = now;
            }
            *reserve += floor_period_;
            return true;
        }
        // ECO keeps its reserved rate. NORMAL leaves one surplus permit available to BOOST.
        const auto required = mode == InferenceMode::boost ? 1.0 : 2.0;
        if (mode == InferenceMode::eco || credit_ < required) {
            return false;
        }
        credit_ -= 1;
        return true;
    }

private:
    std::mutex mutex_;
    double extra_fps_;
    Clock::duration floor_period_;
    std::vector<std::optional<Clock::time_point>> next_reserve_;
    Clock::time_point updated_ = Clock::now();
    double credit_ = 0;
};

}  // namespace citylens::vision
