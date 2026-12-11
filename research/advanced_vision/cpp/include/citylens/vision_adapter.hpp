// CityLens advanced vision — C++ reference adapter for the C++ Engine.
//
// Mirrors research/advanced_vision/citylens_vision/{detectors,tiling,boxes}.py:
//   * YOLOX ONNX preprocessing (letterbox top-left, pad 114, BGR planar float, no normalisation),
//   * raw-head decode (strides 8/16/32), COCO -> CityLens class mapping,
//   * window planning (full / ROI / overlapping tiles in horizontal bands),
//   * per-window class-aware NMS, fragment dropping on inner edges, non-maximum merging.
// Input pixels are RGB8 exactly as in engine/common/frame.hpp (FrameView); the RGB->BGR swap
// required by YOLOX happens here. No OpenCV dependency: resizing re-implements OpenCV's
// INTER_AREA (downscale) and INTER_LINEAR (upscale) so results match the Python harness.
//
// Thread-safety: one YoloxDetector per inference thread (Ort::Session::Run is thread-safe,
// but the scratch buffers are not).
#pragma once

#include <onnxruntime_cxx_api.h>

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace citylens::advanced_vision {

// Same order as citylens::ObjectClass (engine/vision/tracker.hpp).
enum class ClassId : int { person = 0, car = 1, bus = 2, truck = 3, bicycle = 4, motorcycle = 5, other = 6 };

struct Detection {
    float x0, y0, x1, y1;  // frame pixels
    float score;
    ClassId cls;
};

struct ImageView {  // RGB8, row-major; may point inside a larger frame
    const std::uint8_t* data;
    int width;
    int height;
    std::size_t row_stride;  // bytes
};

struct Window {
    int x0, y0, x1, y1;
    bool operator==(const Window&) const = default;
};

struct TileBand {
    float y0 = 0.f, y1 = 1.f;  // fractions of the region height
    int tile = 640;
    float overlap = 0.25f;
};

struct TilePlan {
    enum class Mode { full, roi, tiles } mode = Mode::full;
    std::vector<TileBand> bands;
    bool full_frame_pass = true;
    float roi_margin = 0.05f;
    float merge_iou = 0.55f;
    float merge_ios = 0.80f;
};

std::vector<Window> plan_windows(int width, int height, const TilePlan& plan, std::optional<Window> roi = std::nullopt);

class YoloxDetector {
public:
    // input_h/input_w must be multiples of 32; a static-shape model must match them.
    YoloxDetector(const std::string& model_path, int input_h, int input_w, int intra_threads = 0,
                  bool cuda = false);
    std::vector<Detection> detect(const ImageView& img, float conf);

private:
    Ort::Env env_;
    Ort::Session session_{nullptr};
    std::string input_name_, output_name_;
    int in_h_, in_w_;
    std::vector<float> grid_xy_, grid_stride_;
    std::vector<float> chw_;
    std::vector<std::uint8_t> bgr_;
    bool verify_cuda_ = false;
};

std::vector<Detection> nms(std::vector<Detection> dets, float iou_thr);
std::vector<Detection> merge_duplicates(std::vector<Detection> dets, float iou_thr, float ios_thr);

// Full strategy for one frame: windows -> detector -> shift/clip -> fragment drop -> NMS -> merge.
std::vector<Detection> run_plan(YoloxDetector& det, const ImageView& frame, const std::vector<Window>& windows,
                                const TilePlan& plan, float conf, float nms_iou);

}  // namespace citylens::advanced_vision
