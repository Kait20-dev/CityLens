#pragma once

#include "scheduler/inference_scheduler.hpp"
#include "vision/observation_image.hpp"

namespace citylens::vision {

struct AdaptiveConfig {
    double eco_fps = 2;
    double boost_fps = 15;
    double idle_seconds = 3;
    double boost_hold_seconds = 1;
    double motion_fraction = 0.006;
    double boost_motion_fraction = 0.12;
    int pixel_delta = 12;
    double line_distance = 0.025;
    double track_speed = 0.22;
    int crowd_tracks = 12;
    double uncertain_confidence = 0.35;
};

class AdaptiveScheduler final : public InferenceScheduler {
public:
    explicit AdaptiveScheduler(AdaptiveConfig config) : config_(config) {}
    void set_zones(const std::vector<Zone>& zones);
    void observe_tracks(const std::vector<Track>& tracks, const std::vector<Zone>& zones);
    void set_source_fps(double fps) { source_fps_ = fps; }
    void require_normal(bool value) { require_normal_ = value; }
    void retry_pending() { next_.reset(); }
    InferenceDecision decide(FrameView frame, double normal_fps, bool adaptive) override;

private:
    AdaptiveConfig config_;
    cv::Mat previous_;
    cv::Mat roi_;
    double source_fps_ = 0;
    bool active_ = false;
    bool require_normal_ = false;
    std::string_view track_risk_;
    InferenceMode mode_ = InferenceMode::fixed;
    std::string_view reason_ = "fixed";
    std::optional<double> next_;
    double last_activity_ = 0;
    double last_boost_ = 0;
};

}  // namespace citylens::vision
