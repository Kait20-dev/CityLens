#include "vision/detector.hpp"

#include <opencv2/imgproc.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <iostream>
#include <stdexcept>

namespace citylens::vision {
namespace {

using Clock = std::chrono::steady_clock;

struct GridCell {
    float x;
    float y;
    float stride;
};

std::vector<GridCell> grid(int width, int height) {
    std::vector<GridCell> cells;
    for (const int stride : {8, 16, 32}) {
        for (int y = 0; y < height / stride; ++y) {
            for (int x = 0; x < width / stride; ++x) {
                cells.push_back({static_cast<float>(x), static_cast<float>(y), static_cast<float>(stride)});
            }
        }
    }
    return cells;
}

std::optional<ObjectClass> coco_class(int index) {
    switch (index) {
        case 0: return ObjectClass::person;
        case 1: return ObjectClass::bicycle;
        case 2: return ObjectClass::car;
        case 3: return ObjectClass::motorcycle;
        case 5: return ObjectClass::bus;
        case 7: return ObjectClass::truck;
        default: return std::nullopt;
    }
}

double iou(const BoundingBox& a, const BoundingBox& b) {
    const auto x = std::min(a.origin.x + a.width, b.origin.x + b.width) -
                   std::max(a.origin.x, b.origin.x);
    const auto y = std::min(a.origin.y + a.height, b.origin.y + b.height) -
                   std::max(a.origin.y, b.origin.y);
    const auto area = std::max(0.0, x) * std::max(0.0, y);
    return area / (a.width * a.height + b.width * b.height - area);
}

void check_shape(const Ort::Value& output, std::size_t cells) {
    auto info = output.GetTensorTypeAndShapeInfo();
    if (info.GetElementType() != ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT ||
        info.GetShape() != std::vector<std::int64_t>{1, static_cast<std::int64_t>(cells), 85}) {
        throw std::runtime_error("Expected raw YOLOX COCO output [1, grid, 85]");
    }
}

}  // namespace

YoloXDetector::YoloXDetector(const DetectorConfig& config) : config_(config) {
    const auto available = Ort::GetAvailableProviders();
    std::vector<std::string> candidates;
    if (config.device == "auto") {
        for (const std::string name : {"CUDA", "CoreML"}) {
            if (std::ranges::find(available, name + "ExecutionProvider") != available.end()) {
                candidates.push_back(name);
            }
        }
        if (candidates.empty() || config.fallback_cpu) {
            candidates.emplace_back("CPU");
        }
    } else if (config.device == "cpu") {
        candidates.emplace_back("CPU");
    } else if (config.device == "cuda" || config.device == "coreml") {
        candidates.emplace_back(config.device == "cuda" ? "CUDA" : "CoreML");
        if (config.fallback_cpu) {
            candidates.emplace_back("CPU");
        }
    } else {
        throw std::invalid_argument("device must be auto, cpu, cuda or coreml");
    }

    for (std::size_t index = 0; index < candidates.size(); ++index) {
        const auto& provider = candidates[index];
        try {
            if (std::ranges::find(available, provider + "ExecutionProvider") == available.end()) {
                throw std::runtime_error("provider is absent from this ONNX Runtime build");
            }
            create_session(provider);
            std::vector<float> warmup(3ULL * config_.input_width * config_.input_height, 114.0F);
            auto result = run(warmup);
            check_shape(result.front(), grid(config_.input_width, config_.input_height).size());
            provider_ = provider;
            return;
        } catch (const std::exception& error) {
            if (index + 1 == candidates.size()) {
                throw;
            }
            std::cerr << "Warning: " << provider << " unavailable (" << error.what()
                      << "); trying " << candidates[index + 1] << '\n';
            session_ = Ort::Session(nullptr);
        }
    }
    throw std::runtime_error("No ONNX Runtime provider selected");
}

void YoloXDetector::create_session(const std::string& provider) {
    Ort::SessionOptions options;
    options.SetIntraOpNumThreads(config_.threads);
    options.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_EXTENDED);
    if (provider == "CUDA") {
        options.AppendExecutionProvider_CUDA(OrtCUDAProviderOptions{});
    } else if (provider == "CoreML") {
        options.AppendExecutionProvider("CoreML", {{"MLComputeUnits", "ALL"}});
    }
    session_ = Ort::Session(environment_, config_.model.c_str(), options);
    if (session_.GetInputCount() != 1 || session_.GetOutputCount() != 1) {
        throw std::runtime_error("Expected one YOLOX input and output");
    }
    const auto type = session_.GetInputTypeInfo(0);
    const auto info = type.GetTensorTypeAndShapeInfo();
    const auto shape = info.GetShape();
    const std::array<std::int64_t, 4> expected{1, 3, config_.input_height, config_.input_width};
    if (info.GetElementType() != ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT || shape.size() != expected.size()) {
        throw std::runtime_error("Expected YOLOX float32 NCHW input");
    }
    for (std::size_t i = 0; i < shape.size(); ++i) {
        if (shape[i] >= 0 && shape[i] != expected[i]) {
            throw std::runtime_error("Configured dimensions do not match ONNX input");
        }
    }
    Ort::AllocatorWithDefaultOptions allocator;
    input_name_ = session_.GetInputNameAllocated(0, allocator).get();
    output_name_ = session_.GetOutputNameAllocated(0, allocator).get();
}

std::vector<Ort::Value> YoloXDetector::run(std::vector<float>& input) {
    const std::array<std::int64_t, 4> shape{1, 3, config_.input_height, config_.input_width};
    const auto memory = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    auto tensor = Ort::Value::CreateTensor<float>(memory, input.data(), input.size(), shape.data(), shape.size());
    const char* names[] = {input_name_.c_str()};
    const char* outputs[] = {output_name_.c_str()};
    std::lock_guard lock(run_mutex_);
    return session_.Run(Ort::RunOptions{nullptr}, names, &tensor, 1, outputs, 1);
}

const std::string& YoloXDetector::provider() const {
    return provider_;
}

Inference YoloXDetector::detect(FrameView frame) {
    const double ratio = std::min(static_cast<double>(config_.input_width) / frame.width,
                                  static_cast<double>(config_.input_height) / frame.height);
    cv::Mat source(static_cast<int>(frame.height), static_cast<int>(frame.width), CV_8UC3,
                   const_cast<std::byte*>(frame.pixels.data()), frame.row_stride);
    cv::Mat scaled;
    cv::resize(source, scaled, {std::max(1, static_cast<int>(frame.width * ratio)),
                                std::max(1, static_cast<int>(frame.height * ratio))});
    const auto plane = static_cast<std::size_t>(config_.input_width) * config_.input_height;
    std::vector<float> input(3 * plane, 114.0F);
    for (int y = 0; y < scaled.rows; ++y) {
        const auto* row = scaled.ptr<cv::Vec3b>(y);
        for (int x = 0; x < scaled.cols; ++x) {
            const auto offset = static_cast<std::size_t>(y) * config_.input_width + x;
            for (int channel = 0; channel < 3; ++channel) {
                input[channel * plane + offset] = row[x][2 - channel];
            }
        }
    }
    const auto before = Clock::now();
    const auto values = run(input);
    const auto latency = std::chrono::duration<double, std::milli>(Clock::now() - before).count();
    const auto cells = grid(config_.input_width, config_.input_height);
    check_shape(values.front(), cells.size());
    const auto* prediction = values.front().GetTensorData<float>();
    std::vector<Detection> candidates;
    for (const auto& cell : cells) {
        const auto* row = prediction;
        prediction += 85;
        if (!(row[4] >= config_.confidence) || !std::isfinite(row[4])) {
            continue;
        }
        const auto* best = std::max_element(row + 5, row + 85);
        const auto object = coco_class(static_cast<int>(best - row - 5));
        const auto score = row[4] * *best;
        if (!object || !(score >= config_.confidence && score <= 1.0F)) {
            continue;
        }
        const auto cx = (row[0] + cell.x) * cell.stride;
        const auto cy = (row[1] + cell.y) * cell.stride;
        const auto w = std::exp(row[2]) * cell.stride;
        const auto h = std::exp(row[3]) * cell.stride;
        if (!std::isfinite(cx) || !std::isfinite(cy) || !std::isfinite(w) || !std::isfinite(h)) {
            continue;
        }
        const auto x1 = std::clamp((cx - w / 2) / (ratio * frame.width), 0.0, 1.0);
        const auto y1 = std::clamp((cy - h / 2) / (ratio * frame.height), 0.0, 1.0);
        const auto x2 = std::clamp((cx + w / 2) / (ratio * frame.width), 0.0, 1.0);
        const auto y2 = std::clamp((cy + h / 2) / (ratio * frame.height), 0.0, 1.0);
        if (x2 > x1 && y2 > y1) {
            candidates.push_back({*object, score, {{x1, y1}, x2 - x1, y2 - y1}});
        }
    }
    std::stable_sort(candidates.begin(), candidates.end(),
                     [](auto& a, auto& b) { return a.confidence > b.confidence; });
    const auto capped = std::min<std::size_t>(candidates.size(), 1000);
    std::vector<Detection> detections;
    for (std::size_t i = 0; i < capped && detections.size() < 256; ++i) {
        const auto& candidate = candidates[i];
        if (std::none_of(detections.begin(), detections.end(), [&](const auto& kept) {
                return kept.object_class == candidate.object_class && iou(kept.bbox, candidate.bbox) > config_.nms_iou;
            })) {
            detections.push_back(candidate);
        }
    }
    return {std::move(detections), latency};
}

}  // namespace citylens::vision
