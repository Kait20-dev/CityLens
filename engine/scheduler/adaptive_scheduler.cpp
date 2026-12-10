#include "scheduler/adaptive_scheduler.hpp"

#include <algorithm>
#include <cmath>
#include <iterator>

namespace citylens::vision {
namespace {
const cv::Size motion_size{192, 108};

double distance_to_line(Point point, Point a, Point b) {
    const auto dx = b.x - a.x;
    const auto dy = b.y - a.y;
    const auto length_squared = dx * dx + dy * dy;
    const auto ratio = length_squared > 0
        ? std::clamp(((point.x - a.x) * dx + (point.y - a.y) * dy) / length_squared, 0.0, 1.0) : 0;
    return std::hypot(point.x - a.x - ratio * dx, point.y - a.y - ratio * dy);
}
}

void AdaptiveScheduler::set_zones(const std::vector<Zone>& zones) {
    roi_ = observation_roi(zones, motion_size, true);
    if (cv::countNonZero(roi_) == 0) {
        roi_.setTo(255);
    }
}

void AdaptiveScheduler::observe_tracks(const std::vector<Track>& tracks, const std::vector<Zone>& zones) {
    int people = 0;
    track_risk_ = {};
    for (const auto& track : tracks) {
        if (track.object.object_class != ObjectClass::person) {
            continue;
        }
        ++people;
        const auto ground = ground_point(track.object.bbox);
        if (std::ranges::any_of(zones, [&](const Zone& zone) {
            if (!zone.line) {
                return false;
            }
            const auto distance = distance_to_line(ground, zone.points[0], zone.points[1]);
            if (distance >= config_.line_distance) {
                return false;
            }
            if (track.trajectory.size() < 2) {
                return true;
            }
            const auto previous = std::prev(track.trajectory.end(), 2)->ground;
            return distance <= distance_to_line(previous, zone.points[0], zone.points[1]);
        })) {
            track_risk_ = "near_line";
        } else if (track_risk_.empty() && std::hypot(track.velocity.x, track.velocity.y) > config_.track_speed) {
            track_risk_ = "fast_track";
        } else if (track_risk_.empty() && track.trajectory.size() >= 2 &&
                   track.object.confidence < config_.uncertain_confidence &&
                   track.trajectory.back().time_sec - std::prev(track.trajectory.end(), 2)->time_sec > 0.19) {
            track_risk_ = "uncertain_track";
        }
    }
    if (track_risk_.empty() && people >= config_.crowd_tracks) {
        track_risk_ = "crowd";
    }
    active_ = people > 0;
}

InferenceDecision AdaptiveScheduler::decide(FrameView frame, double normal_fps, bool adaptive) {
    // Relative time preserves the cadence on streams with large epoch timestamps.
    const auto now = std::chrono::duration<double>(frame.timestamp.time_since_epoch()).count();
    auto mode = InferenceMode::fixed;
    auto reason = std::string_view("fixed");
    double fps = normal_fps;
    if (adaptive) {
        auto image = observation_image(frame, motion_size);
        cv::GaussianBlur(image, image, {3, 3}, 0);
        const bool first = previous_.empty();
        double motion = 0;
        if (!first) {
            cv::Mat difference;
            cv::absdiff(image, previous_, difference);
            cv::compare(difference, config_.pixel_delta, difference, cv::CMP_GE);
            if (!roi_.empty()) {
                cv::bitwise_and(difference, roi_, difference);
            }
            const auto pixels = roi_.empty() ? image.total() : static_cast<std::size_t>(cv::countNonZero(roi_));
            motion = static_cast<double>(cv::countNonZero(difference)) / std::max<std::size_t>(1, pixels);
        }
        previous_ = std::move(image);
        if (first || active_ || require_normal_ || motion >= config_.motion_fraction) {
            last_activity_ = now;
        }
        const bool boost = !track_risk_.empty() || motion >= config_.boost_motion_fraction;
        if (boost) {
            last_boost_ = now;
        }
        if (boost || (mode_ == InferenceMode::boost && now - last_boost_ < config_.boost_hold_seconds)) {
            mode = InferenceMode::boost;
            fps = std::max(normal_fps, config_.boost_fps);
            reason = boost ? (track_risk_.empty() ? "high_motion" : track_risk_) : "boost_hold";
        } else if (now - last_activity_ < config_.idle_seconds) {
            mode = InferenceMode::normal;
            reason = first ? "startup" : active_ ? "active_tracks" :
                require_normal_ ? "visibility_degraded" : "roi_motion";
        } else {
            mode = InferenceMode::eco;
            fps = std::min(normal_fps, config_.eco_fps);
            reason = "idle";
        }
    }
    if (source_fps_ > 0) {
        fps = std::min(fps, source_fps_);
    }
    // Greater cadence takes effect on the very next frame.
    if (mode > mode_) {
        next_.reset();
    }
    if (mode != mode_) {
        reason_ = reason;
    }
    mode_ = mode;
    const double period = 1 / fps;
    const bool run = !next_ || now + 0.001 >= *next_;
    if (run) {
        if (!next_ || now - *next_ > period) {
            next_ = now;
        }
        *next_ += period;
    }
    return {run, mode, fps, reason_};
}

}  // namespace citylens::vision
