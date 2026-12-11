#include "vision/runtime.hpp"

#include <opencv2/imgcodecs.hpp>

#include <algorithm>
#include <cmath>
#include <fstream>
#include <set>
#include <stdexcept>

namespace citylens::vision {
namespace {

double bounded(const Json& object, const char* key, double default_value, double min, double max) {
    const auto value = object.value(key, default_value);
    if (!std::isfinite(value) || value < min || value > max) {
        throw std::invalid_argument(std::string("Invalid configuration field: ") + key);
    }
    return value;
}

int integer(const Json& object, const char* key, int default_value, int min, int max) {
    if (object.contains(key) && !object[key].is_number_integer()) {
        throw std::invalid_argument(std::string("Expected integer configuration field: ") + key);
    }
    return static_cast<int>(bounded(object, key, default_value, min, max));
}

}  // namespace

std::vector<Zone> load_zones(const Json& values) {
    if (!values.is_array() || values.size() > 64) {
        throw std::invalid_argument("zones must be an array of up to 64 zones");
    }
    std::vector<Zone> zones;
    for (const auto& value : values) {
        if (!value.value("enabled", true)) {
            continue;
        }
        const auto type = value.at("type").get<std::string>();
        if (type != "line" && type != "polygon") {
            throw std::invalid_argument("Zone type must be line or polygon");
        }
        if (!value.at("points").is_array()) {
            throw std::invalid_argument("Zone points must be an array");
        }
        Zone zone{value.at("id").get<std::string>(), type == "line", {}};
        for (const auto& point : value.at("points")) {
            zone.points.push_back({point.at("x").get<double>(), point.at("y").get<double>()});
        }
        if (value.contains("mask_path")) {
            const auto image = cv::imread(value["mask_path"].get<std::string>(), cv::IMREAD_GRAYSCALE);
            if (image.empty() || !image.isContinuous() || image.cols > 8192 || image.rows > 8192) {
                throw std::invalid_argument("Cannot load occupancy mask");
            }
            auto mask = std::make_shared<GroundMask>();
            mask->width = static_cast<std::size_t>(image.cols);
            mask->height = static_cast<std::size_t>(image.rows);
            mask->pixels.assign(image.data, image.data + mask->width * mask->height);
            zone.mask = std::move(mask);
        }
        zones.push_back(std::move(zone));
    }
    validate_zones(zones);
    return zones;
}

EngineConfig load_config(const std::filesystem::path& path) {
    std::ifstream input(path);
    if (!input) {
        throw std::runtime_error("Cannot open Engine configuration");
    }
    const auto root = Json::parse(input);
    EngineConfig config;
    const auto& detector = root.at("detector");
    config.detector.model = detector.at("model").get<std::string>();
    config.detector.device = detector.value("device", std::string("auto"));
    config.detector.fallback_cpu = detector.value("fallback_cpu", true);
    config.detector.input_width = integer(detector, "input_width", 416, 32, 1920);
    config.detector.input_height = integer(detector, "input_height", 416, 32, 1920);
    config.detector.threads = integer(detector, "threads", 2, 1, 64);
    config.detector.confidence = static_cast<float>(bounded(detector, "confidence", 0.30, 0.01, 1));
    config.detector.nms_iou = static_cast<float>(bounded(detector, "nms_iou", 0.45, 0.01, 1));
    config.detector.adapter = detector.value("adapter", std::string("legacy"));
    if (config.detector.adapter != "legacy" && config.detector.adapter != "advanced") {
        throw std::invalid_argument("detector.adapter must be legacy or advanced");
    }
    config.detector.tile_size = integer(detector, "tile_size", 640, 32, 1920);
    config.detector.tile_overlap = static_cast<float>(bounded(detector, "tile_overlap", 0.35, 0, 0.8));
    config.detector.full_frame_pass = detector.value("full_frame_pass", true);
    if (config.detector.model.empty() || config.detector.input_width % 32 || config.detector.input_height % 32) {
        throw std::invalid_argument("A model path and input dimensions divisible by 32 are required");
    }
    const auto& worker = root.at("worker");
    config.worker.id = worker.at("id").get<std::string>();
    config.worker.backend_url = worker.value("backend_url", std::string());
    config.worker.queue_capacity = integer(worker, "queue_capacity", 128, 1, 4096);
    config.worker.heartbeat_seconds = integer(worker, "heartbeat_seconds", 10, 1, 60);
    if (worker.contains("inference_budget_fps")) {
        config.worker.budget_fps = bounded(worker, "inference_budget_fps", 20, 0.2, 1920);
        config.worker.reserved_fps = bounded(worker, "reserved_inference_fps", 2, 0.2, 120);
    }
    if (config.worker.id.empty()) {
        throw std::invalid_argument("worker.id is required");
    }

    const auto& cameras = root.at("cameras");
    if (!cameras.is_array() || cameras.empty() || cameras.size() > 16) {
        throw std::invalid_argument("Provide between 1 and 16 cameras");
    }
    std::set<std::string> ids;
    std::set<std::string> output_paths;
    for (const auto& value : cameras) {
        CameraConfig camera;
        camera.id = value.at("id").get<std::string>();
        camera.uri = value.at("source").at("uri").get<std::string>();
        camera.source_type = value.at("source").value("type", std::string("file"));
        if (camera.id.empty() || camera.uri.empty() || !ids.insert(camera.id).second) {
            throw std::invalid_argument("Camera id and source URI must be nonempty and camera id unique");
        }
        if (camera.source_type != "file" && camera.source_type != "rtsp" && camera.source_type != "http") {
            throw std::invalid_argument("Supported source types: file, rtsp, http");
        }
        if (value.contains("recording_start_unix_ms")) {
            const auto time = bounded(value, "recording_start_unix_ms", 0.0, 0.0, 253402214400000.0);
            if (camera.source_type != "file" || !value.at("recording_start_unix_ms").is_number_integer()) {
                throw std::invalid_argument("Recording start is an integer Unix time in ms for files");
            }
            camera.recording_start = std::chrono::sys_time<std::chrono::milliseconds>{
                std::chrono::milliseconds(static_cast<std::int64_t>(time))};
        }
        camera.zones = load_zones(value.value("zones", Json::array()));
        camera.target_fps = bounded(value, "target_fps", 10, 0.2, 120);
        camera.tracker = value.value("tracker", std::string("legacy"));
        if (camera.tracker != "legacy" && camera.tracker != "bytetrack_dt") {
            throw std::invalid_argument("camera.tracker must be legacy or bytetrack_dt");
        }
        camera.inherit_adaptive = !value.contains("adaptive");
        if (value.contains("adaptive") && value.at("adaptive") != false) {
            const auto& adaptive = value.at("adaptive");
            if (!adaptive.is_object()) {
                throw std::invalid_argument("adaptive must be an object or false");
            }
            AdaptiveConfig settings;
            settings.eco_fps = bounded(adaptive, "eco_fps", settings.eco_fps, 0.2, 120);
            settings.boost_fps = bounded(adaptive, "boost_fps", settings.boost_fps, 0.2, 120);
            settings.idle_seconds = bounded(adaptive, "idle_seconds", settings.idle_seconds, 0.2, 300);
            settings.boost_hold_seconds = bounded(adaptive, "boost_hold_seconds", settings.boost_hold_seconds, 0.1, 60);
            settings.motion_fraction = bounded(adaptive, "motion_fraction", settings.motion_fraction, 0.0001, 1);
            settings.boost_motion_fraction = bounded(adaptive, "boost_motion_fraction",
                                                     settings.boost_motion_fraction, settings.motion_fraction, 1);
            settings.pixel_delta = integer(adaptive, "pixel_delta", settings.pixel_delta, 1, 255);
            settings.line_distance = bounded(adaptive, "line_distance", settings.line_distance, 0.001, 1);
            settings.track_speed = bounded(adaptive, "track_speed", settings.track_speed, 0.001, 10);
            settings.crowd_tracks = integer(adaptive, "crowd_tracks", settings.crowd_tracks, 1, 1024);
            settings.uncertain_confidence = bounded(adaptive, "uncertain_confidence",
                                                    settings.uncertain_confidence, 0, 1);
            camera.adaptive = settings;
        }
        if (value.contains("analyze_visibility")) {
            camera.analyze_visibility = value.at("analyze_visibility").get<bool>();
        }
        if (value.contains("image_to_ground")) {
            auto m = value.at("image_to_ground").get<GroundProjection>();
            const auto determinant = m[0] * (m[4] * m[8] - m[5] * m[7]) -
                m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]);
            if (value.at("image_to_ground").size() != m.size() ||
                !std::ranges::all_of(m, [](double x) { return std::isfinite(x); }) ||
                !std::isfinite(determinant) || determinant == 0) {
                throw std::invalid_argument("Invalid image_to_ground projection");
            }
            camera.ground_projection = m;
        }

        camera.report_seconds = bounded(value, "report_seconds", 1, 0.1, 60);
        camera.lost_seconds = bounded(value, "lost_seconds", 0.8, 0.1, 30);
        camera.line_deadband = bounded(value, "line_deadband", 0.015, 0.001, 0.2);
        camera.new_track_confidence = bounded(value, "new_track_confidence", 0.4,
                                             static_cast<double>(config.detector.confidence) - 1e-7, 1);
        camera.allow_unknown_visibility = value.value("allow_unknown_visibility", false);
        camera.realtime = value.value("realtime", false);
        camera.max_frames = integer(value, "max_frames", 0, 0, 100000000);
        camera.inference_view = value.value("inference_view", std::string("full"));
        if (camera.inference_view != "full" && camera.inference_view != "roi" && camera.inference_view != "tile") {
            throw std::invalid_argument("inference_view must be full, roi or tile");
        }
        camera.debug_output = value.value("debug_output", std::string());
        camera.trace_output = value.value("trace_output", std::string());
        camera.preview_output = value.value("preview_output", std::string());
        for (const auto* configured_path : {&camera.debug_output, &camera.trace_output, &camera.preview_output}) {
            if (configured_path->empty()) {
                continue;
            }
            const auto output = std::filesystem::absolute(*configured_path).lexically_normal();
            if ((camera.source_type == "file" &&
                 output == std::filesystem::absolute(camera.uri).lexically_normal()) ||
                std::filesystem::exists(output) || !output_paths.insert(output.string()).second) {
                throw std::invalid_argument("Debug and trace output must be new, distinct files");
            }
        }
        config.cameras.push_back(std::move(camera));
    }
    if (config.worker.budget_fps) {
        if (*config.worker.budget_fps < config.worker.reserved_fps * config.cameras.size()) {
            throw std::invalid_argument("Inference budget must cover all camera reserves");
        }
        for (const auto& camera : config.cameras) {
            if (!camera.adaptive || !camera.visibility_enabled() ||
                (camera.source_type == "file" && !camera.realtime) ||
                config.worker.reserved_fps > std::min(camera.target_fps, camera.adaptive->eco_fps)) {
                throw std::invalid_argument("Budget requires adaptive visibility, realtime sources and reserves within ECO");
            }
        }
    }
    return config;
}

}  // namespace citylens::vision
