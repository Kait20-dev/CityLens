#pragma once

#include "vision/analysis.hpp"
#include "citylens/vision_adapter.hpp"

#include <onnxruntime_cxx_api.h>

#include <filesystem>
#include <mutex>

namespace citylens::vision {

struct DetectorConfig {
    std::filesystem::path model;
    std::string device = "auto";
    bool fallback_cpu = true;
    int input_width = 416;
    int input_height = 416;
    int threads = 2;
    float confidence = 0.30F;
    float nms_iou = 0.45F;
    std::string adapter = "legacy";
    int tile_size = 640;
    float tile_overlap = 0.35F;
    bool full_frame_pass = true;
};

struct Inference {
    std::vector<Detection> detections;
    double latency_ms;
};

class YoloXDetector {
public:
    explicit YoloXDetector(const DetectorConfig& config);
    Inference detect(FrameView frame);
    Inference detect(FrameView frame, const std::vector<Zone>& zones, std::string_view view);
    const std::string& provider() const;

private:
    void create_session(const std::string& provider);
    std::vector<Ort::Value> run(std::vector<float>& input);

    DetectorConfig config_;
    Ort::Env environment_{ORT_LOGGING_LEVEL_WARNING, "CityLens"};
    Ort::Session session_{nullptr};
    std::string input_name_;
    std::string output_name_;
    std::string provider_;
    std::mutex run_mutex_;
    std::unique_ptr<advanced_vision::YoloxDetector> advanced_;
};

}  // namespace citylens::vision
