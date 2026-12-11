#pragma once

#include "ingestion/frame_source.hpp"
#include "scheduler/adaptive_scheduler.hpp"
#include "scheduler/inference_budget.hpp"
#include "visibility/opencv_visibility.hpp"
#include "vision/backend_client.hpp"
#include "vision/detector.hpp"

#include <atomic>
#include <functional>
#include <stop_token>

namespace citylens::vision {

struct CameraConfig {
    std::string id;
    std::string uri;
    std::string source_type = "file";
    std::optional<std::chrono::sys_time<std::chrono::milliseconds>> recording_start;
    std::vector<Zone> zones;
    double target_fps = 10;
    std::optional<AdaptiveConfig> adaptive;
    bool inherit_adaptive = true;
    std::optional<bool> analyze_visibility;
    bool visibility_enabled() const { return analyze_visibility.value_or(adaptive.has_value()); }
    std::optional<GroundProjection> ground_projection;
    double report_seconds = 1;
    double lost_seconds = 0.8;
    double line_deadband = 0.015;
    double new_track_confidence = 0.4;
    std::string tracker = "legacy";
    bool allow_unknown_visibility = false;
    bool realtime = false;
    std::size_t max_frames = 0;
    std::string debug_output;
    std::string preview_output;
    std::string trace_output;
    std::string inference_view = "full";
};

struct Hooks {
    // Собственный экземпляр анализатора и scheduler для каждой камеры.
    VisibilityAnalyzer* visibility = nullptr;
    InferenceScheduler* scheduler = nullptr;
    std::function<std::optional<std::vector<Zone>>(FrameView)> zones;
    // FrameView действителен только во время вызова. Треки содержат до 32 точек.
    std::function<void(FrameView, const std::vector<Track>&)> geometry;
};

struct WorkerConfig {
    std::string id;
    std::string backend_url;
    std::size_t queue_capacity = 128;
    int heartbeat_seconds = 10;
    std::optional<double> budget_fps;
    double reserved_fps = 2;
};

struct EngineConfig {
    DetectorConfig detector;
    WorkerConfig worker;
    std::vector<CameraConfig> cameras;
};

EngineConfig load_config(const std::filesystem::path& path);
std::vector<Zone> load_zones(const Json& values);
Json run_camera(const CameraConfig& camera, std::string_view worker_id,
                YoloXDetector& detector, SendQueue* sender, Hooks hooks,
                std::atomic<double>& worker_fps, std::stop_token stop,
                InferenceBudget* budget = nullptr, std::size_t camera_index = 0);

}  // namespace citylens::vision
