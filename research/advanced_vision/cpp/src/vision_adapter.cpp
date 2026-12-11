#include "citylens/vision_adapter.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <limits>
#include <numeric>
#include <set>
#include <stdexcept>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <nlohmann/json.hpp>

namespace citylens::advanced_vision {
namespace {

// COCO-80 index -> CityLens class; -1 = dropped. Mirrors types.COCO_TO_CITYLENS.
constexpr std::array<int, 6> kCocoKeep{0, 1, 2, 3, 5, 7};
constexpr std::array<ClassId, 6> kCocoToCityLens{ClassId::person, ClassId::bicycle, ClassId::car,
                                                 ClassId::motorcycle, ClassId::bus, ClassId::truck};

std::uint8_t sat_u8(double v) {
    const long r = std::lround(v);
    return static_cast<std::uint8_t>(std::clamp<long>(r, 0, 255));
}

// OpenCV INTER_AREA for a downscale by an arbitrary (non-integer) factor:
// each destination pixel is the area-weighted mean of the source pixels it covers.
void resize_area(const ImageView& src, int dw, int dh, std::uint8_t* dst /*BGR*/, bool swap_rb) {
    const double sx = static_cast<double>(src.width) / dw;
    const double sy = static_cast<double>(src.height) / dh;
    struct Tap {
        int src;
        double w;
    };
    auto taps = [](int dn, double scale, int sn) {
        std::vector<std::vector<Tap>> t(dn);
        for (int d = 0; d < dn; ++d) {
            const double f0 = d * scale, f1 = std::min((d + 1) * scale, static_cast<double>(sn));
            for (int s = static_cast<int>(std::floor(f0)); s < static_cast<int>(std::ceil(f1)); ++s) {
                const double w = std::min<double>(s + 1, f1) - std::max<double>(s, f0);
                if (w > 1e-9) t[d].push_back({s, w / scale});
            }
        }
        return t;
    };
    const auto tx = taps(dw, sx, src.width), ty = taps(dh, sy, src.height);
    std::vector<double> row(static_cast<std::size_t>(dw) * 3);
    for (int y = 0; y < dh; ++y) {
        std::fill(row.begin(), row.end(), 0.0);
        for (const auto& vy : ty[y]) {
            const std::uint8_t* s = src.data + static_cast<std::size_t>(vy.src) * src.row_stride;
            for (int x = 0; x < dw; ++x)
                for (const auto& vx : tx[x])
                    for (int c = 0; c < 3; ++c) row[x * 3 + c] += vy.w * vx.w * s[vx.src * 3 + c];
        }
        std::uint8_t* d = dst + static_cast<std::size_t>(y) * dw * 3;
        for (int x = 0; x < dw; ++x)
            for (int c = 0; c < 3; ++c) d[x * 3 + c] = sat_u8(row[x * 3 + (swap_rb ? 2 - c : c)]);
    }
}

// INTER_LINEAR geometry (half-pixel centres, clamped borders) for upscaling, computed in double.
// OpenCV evaluates the same weights in 11-bit fixed point, so single pixels may differ by
// one grey level; with tiles equal to the network input no upscaling happens and the outputs
// are bit-identical to the Python harness (see tools/compare_cpp.py). An engine that already
// links OpenCV can call cv::resize here for exact parity in every configuration.
void resize_linear(const ImageView& src, int dw, int dh, std::uint8_t* dst, bool swap_rb) {
    const double sx = static_cast<double>(src.width) / dw, sy = static_cast<double>(src.height) / dh;
    for (int y = 0; y < dh; ++y) {
        double fy = (y + 0.5) * sy - 0.5;
        int y0 = static_cast<int>(std::floor(fy));
        double wy = fy - y0;
        if (y0 < 0) y0 = 0, wy = 0;
        const int y1 = std::min(y0 + 1, src.height - 1);
        if (y0 >= src.height - 1) y0 = src.height - 1, wy = 0;
        const std::uint8_t* r0 = src.data + static_cast<std::size_t>(y0) * src.row_stride;
        const std::uint8_t* r1 = src.data + static_cast<std::size_t>(y1) * src.row_stride;
        for (int x = 0; x < dw; ++x) {
            double fx = (x + 0.5) * sx - 0.5;
            int x0 = static_cast<int>(std::floor(fx));
            double wx = fx - x0;
            if (x0 < 0) x0 = 0, wx = 0;
            const int x1 = std::min(x0 + 1, src.width - 1);
            if (x0 >= src.width - 1) x0 = src.width - 1, wx = 0;
            for (int c = 0; c < 3; ++c) {
                const double v = (1 - wy) * ((1 - wx) * r0[x0 * 3 + c] + wx * r0[x1 * 3 + c]) +
                                 wy * ((1 - wx) * r1[x0 * 3 + c] + wx * r1[x1 * 3 + c]);
                dst[(static_cast<std::size_t>(y) * dw + x) * 3 + (swap_rb ? 2 - c : c)] = sat_u8(v);
            }
        }
    }
}

float area(const Detection& d) { return std::max(0.f, d.x1 - d.x0) * std::max(0.f, d.y1 - d.y0); }

float inter(const Detection& a, const Detection& b) {
    const float w = std::min(a.x1, b.x1) - std::max(a.x0, b.x0);
    const float h = std::min(a.y1, b.y1) - std::max(a.y0, b.y0);
    return std::max(0.f, w) * std::max(0.f, h);
}

float iou(const Detection& a, const Detection& b) {
    const float i = inter(a, b);
    return i / std::max(area(a) + area(b) - i, 1e-9f);
}

float ios(const Detection& a, const Detection& b) { return inter(a, b) / std::max(std::min(area(a), area(b)), 1e-9f); }

std::vector<std::size_t> order_by_score(const std::vector<Detection>& d) {
    std::vector<std::size_t> o(d.size());
    std::iota(o.begin(), o.end(), 0);
    std::stable_sort(o.begin(), o.end(), [&](std::size_t a, std::size_t b) { return d[a].score > d[b].score; });
    return o;
}

std::vector<int> axis_starts(int lo, int hi, int size, float overlap) {
    if (hi - lo <= size) return {lo};
    const int step = std::max(1, static_cast<int>(std::nearbyint(size * (1.0 - overlap))));
    std::set<int> s;
    for (int v = lo; v < hi - size; v += step) s.insert(v);
    s.insert(hi - size);
    return {s.begin(), s.end()};
}

void grid_windows(const Window& r, int tile, float overlap, std::vector<Window>& out) {
    const int tw = std::min(tile, r.x1 - r.x0), th = std::min(tile, r.y1 - r.y0);
    for (int y : axis_starts(r.y0, r.y1, th, overlap))
        for (int x : axis_starts(r.x0, r.x1, tw, overlap)) out.push_back({x, y, x + tw, y + th});
}

int overlap_px(const Window& w, const std::vector<Window>& all) {
    constexpr int kInf = std::numeric_limits<int>::max();
    int best = 0;
    for (const auto& o : all) {
        if (o == w) continue;
        const int ox = std::min(w.x1, o.x1) - std::max(w.x0, o.x0);
        const int oy = std::min(w.y1, o.y1) - std::max(w.y0, o.y0);
        if (ox > 0 && oy > 0) {
            const int ov = std::min(ox < (w.x1 - w.x0) ? ox : kInf, oy < (w.y1 - w.y0) ? oy : kInf);
            if (ov < kInf) best = best == 0 ? ov : std::min(best, ov);
        }
    }
    return best;
}

}  // namespace

std::vector<Window> plan_windows(int W, int H, const TilePlan& plan, std::optional<Window> roi) {
    const Window full{0, 0, W, H};
    Window region = full;
    if (roi && plan.mode != TilePlan::Mode::full) {
        const int mx = static_cast<int>(static_cast<double>(plan.roi_margin) * W), my = static_cast<int>(static_cast<double>(plan.roi_margin) * H);
        region = {std::max(0, roi->x0 - mx), std::max(0, roi->y0 - my), std::min(W, roi->x1 + mx), std::min(H, roi->y1 + my)};
    }
    if (plan.mode == TilePlan::Mode::full) return {full};
    std::vector<Window> wins;
    if (plan.mode == TilePlan::Mode::roi) {
        wins.push_back(region);
    } else {
        const int rh = region.y1 - region.y0;
        const auto bands = plan.bands.empty() ? std::vector<TileBand>{TileBand{}} : plan.bands;
        for (const auto& b : bands) {
            int by0 = region.y0 + static_cast<int>(static_cast<double>(b.y0) * rh);
            int by1 = region.y0 + static_cast<int>(static_cast<double>(b.y1) * rh);
            if (by1 - by0 < b.tile) {
                by1 = std::min(region.y1, by0 + b.tile);
                by0 = std::max(region.y0, by1 - b.tile);
            }
            grid_windows({region.x0, by0, region.x1, by1}, b.tile, b.overlap, wins);
        }
    }
    if (plan.full_frame_pass) wins.insert(wins.begin(), full);
    std::vector<Window> uniq;
    for (const auto& w : wins)
        if (std::find(uniq.begin(), uniq.end(), w) == uniq.end()) uniq.push_back(w);
    return uniq;
}

YoloxDetector::YoloxDetector(const std::string& model_path, int input_h, int input_w, int intra_threads,
                             bool cuda)
    : env_(ORT_LOGGING_LEVEL_WARNING, "citylens"), in_h_(input_h), in_w_(input_w), verify_cuda_(cuda) {
    if (in_h_ % 32 || in_w_ % 32) throw std::invalid_argument("YOLOX input must be a multiple of 32");
    Ort::SessionOptions so;
    so.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
    if (intra_threads > 0) so.SetIntraOpNumThreads(intra_threads);
    if (cuda) {
        so.AddConfigEntry("session.disable_cpu_ep_fallback", "1");
        const auto& api = Ort::GetApi();
        OrtCUDAProviderOptionsV2* raw = nullptr;
        Ort::ThrowOnError(api.CreateCUDAProviderOptions(&raw));
        std::unique_ptr<OrtCUDAProviderOptionsV2, decltype(api.ReleaseCUDAProviderOptions)>
            gpu_options(raw, api.ReleaseCUDAProviderOptions);
        const char* keys[] = {"use_tf32"};
        const char* values[] = {"0"};
        Ort::ThrowOnError(api.UpdateCUDAProviderOptions(raw, keys, values, 1));
        so.AppendExecutionProvider_CUDA_V2(*raw);
        const auto prefix = std::filesystem::temp_directory_path() / "citylens-native-cuda";
        so.EnableProfiling(prefix.c_str());
    }
    session_ = Ort::Session(env_, std::filesystem::u8path(model_path).c_str(), so);
    Ort::AllocatorWithDefaultOptions alloc;
    input_name_ = session_.GetInputNameAllocated(0, alloc).get();
    output_name_ = session_.GetOutputNameAllocated(0, alloc).get();
    const auto shape = session_.GetInputTypeInfo(0).GetTensorTypeAndShapeInfo().GetShape();
    if (shape.size() != 4) throw std::runtime_error("unexpected YOLOX input rank");
    if ((shape[2] > 0 && shape[2] != in_h_) || (shape[3] > 0 && shape[3] != in_w_))
        throw std::runtime_error("static-shape model does not match the requested input size");
    for (int s : {8, 16, 32})
        for (int y = 0; y < in_h_ / s; ++y)
            for (int x = 0; x < in_w_ / s; ++x) {
                grid_xy_.push_back(static_cast<float>(x));
                grid_xy_.push_back(static_cast<float>(y));
                grid_stride_.push_back(static_cast<float>(s));
            }
    chw_.resize(static_cast<std::size_t>(3) * in_h_ * in_w_);
    bgr_.resize(static_cast<std::size_t>(3) * in_h_ * in_w_);
}

std::vector<Detection> YoloxDetector::detect(const ImageView& img, float conf) {
    const double r = std::min(static_cast<double>(in_h_) / img.height, static_cast<double>(in_w_) / img.width);
    const int nh = static_cast<int>(std::nearbyint(img.height * r)), nw = static_cast<int>(std::nearbyint(img.width * r));
    std::fill(bgr_.begin(), bgr_.end(), static_cast<std::uint8_t>(114));
    std::vector<std::uint8_t> resized(static_cast<std::size_t>(nw) * nh * 3);
    if (r > 1.0)
        resize_linear(img, nw, nh, resized.data(), true);
    else
        resize_area(img, nw, nh, resized.data(), true);
    for (int y = 0; y < nh; ++y)
        std::copy_n(resized.data() + static_cast<std::size_t>(y) * nw * 3, nw * 3, bgr_.data() + static_cast<std::size_t>(y) * in_w_ * 3);
    const std::size_t plane = static_cast<std::size_t>(in_h_) * in_w_;
    for (std::size_t i = 0; i < plane; ++i)
        for (int c = 0; c < 3; ++c) chw_[c * plane + i] = bgr_[i * 3 + c];

    const std::array<std::int64_t, 4> ishape{1, 3, in_h_, in_w_};
    auto mem = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    Ort::Value input = Ort::Value::CreateTensor<float>(mem, chw_.data(), chw_.size(), ishape.data(), ishape.size());
    const char* in_names[] = {input_name_.c_str()};
    const char* out_names[] = {output_name_.c_str()};
    auto outputs = session_.Run(Ort::RunOptions{nullptr}, in_names, &input, 1, out_names, 1);
    if (verify_cuda_) {
        Ort::AllocatorWithDefaultOptions allocator;
        const auto path = session_.EndProfilingAllocated(allocator);
        std::ifstream profile(std::filesystem::u8path(path.get()));
        const auto events = nlohmann::json::parse(profile);
        int cuda_nodes = 0;
        bool other_provider = false;
        for (const auto& event : events) {
            if (event.value("cat", "") != "Node" || !event.contains("args")) continue;
            const auto provider = event["args"].value("provider", "");
            if (provider == "CUDAExecutionProvider") ++cuda_nodes;
            else if (!provider.empty()) other_provider = true;
        }
        if (!cuda_nodes || other_provider) throw std::runtime_error("CUDA execution proof failed");
        verify_cuda_ = false;
        std::clog << "CUDA operator proof: " << cuda_nodes << " CUDA nodes\n";
    }
    const auto oshape = outputs[0].GetTensorTypeAndShapeInfo().GetShape();
    const std::int64_t anchors = oshape[1], stride = oshape[2];
    if (anchors != static_cast<std::int64_t>(grid_stride_.size()) || stride != 85)
        throw std::runtime_error("unexpected YOLOX output shape");
    const float* raw = outputs[0].GetTensorData<float>();

    std::vector<Detection> out;
    for (std::int64_t a = 0; a < anchors; ++a) {
        const float* p = raw + a * stride;
        int best = 0;
        float best_s = -1.f;
        for (std::size_t k = 0; k < kCocoKeep.size(); ++k) {
            const float s = p[5 + kCocoKeep[k]] * p[4];
            if (s > best_s) best_s = s, best = static_cast<int>(k);
        }
        if (best_s < conf) continue;
        const float s = grid_stride_[a];
        const float cx = (p[0] + grid_xy_[2 * a]) * s, cy = (p[1] + grid_xy_[2 * a + 1]) * s;
        const float w = std::exp(std::clamp(p[2], -10.f, 10.f)) * s, h = std::exp(std::clamp(p[3], -10.f, 10.f)) * s;
        const float inv = static_cast<float>(1.0 / r);
        out.push_back({(cx - w / 2) * inv, (cy - h / 2) * inv, (cx + w / 2) * inv, (cy + h / 2) * inv, best_s, kCocoToCityLens[best]});
    }
    return out;
}

std::vector<Detection> nms(std::vector<Detection> d, float iou_thr) {
    const auto order = order_by_score(d);
    std::vector<bool> sup(d.size(), false);
    std::vector<Detection> keep;
    for (std::size_t p = 0; p < order.size(); ++p) {
        const auto i = order[p];
        if (sup[i]) continue;
        keep.push_back(d[i]);
        for (std::size_t q = p + 1; q < order.size(); ++q) {
            const auto j = order[q];
            if (!sup[j] && d[j].cls == d[i].cls && iou(d[i], d[j]) > iou_thr) sup[j] = true;
        }
    }
    return keep;
}

std::vector<Detection> merge_duplicates(std::vector<Detection> d, float iou_thr, float ios_thr) {
    const auto order = order_by_score(d);
    std::vector<bool> used(d.size(), false);
    std::vector<Detection> out;
    for (std::size_t p = 0; p < order.size(); ++p) {
        const auto i = order[p];
        if (used[i]) continue;
        std::vector<std::size_t> members{i};
        for (std::size_t q = p + 1; q < order.size(); ++q) {
            const auto j = order[q];
            if (!used[j] && d[j].cls == d[i].cls && (iou(d[i], d[j]) > iou_thr || ios(d[i], d[j]) > ios_thr)) members.push_back(j);
        }
        double sw = 0, x0 = 0, y0 = 0, x1 = 0, y1 = 0;
        const float lead_area = area(d[i]);
        for (auto m : members) {
            used[m] = true;
            if (area(d[m]) < 0.6f * lead_area) continue;  // keep the leader's extent over a fragment
            const double w = d[m].score;
            sw += w, x0 += w * d[m].x0, y0 += w * d[m].y0, x1 += w * d[m].x1, y1 += w * d[m].y1;
        }
        out.push_back({static_cast<float>(x0 / sw), static_cast<float>(y0 / sw), static_cast<float>(x1 / sw),
                       static_cast<float>(y1 / sw), d[i].score, d[i].cls});
    }
    return out;
}

std::vector<Detection> run_plan(YoloxDetector& det, const ImageView& frame, const std::vector<Window>& windows,
                                const TilePlan& plan, float conf, float nms_iou) {
    const int W = frame.width, H = frame.height;
    const Window full{0, 0, W, H};
    std::vector<Detection> all;
    for (const auto& w : windows) {
        const ImageView crop{frame.data + static_cast<std::size_t>(w.y0) * frame.row_stride + static_cast<std::size_t>(w.x0) * 3,
                             w.x1 - w.x0, w.y1 - w.y0, frame.row_stride};
        auto d = det.detect(crop, conf);
        const float ox = static_cast<float>(w.x0), oy = static_cast<float>(w.y0);
        const float fw = static_cast<float>(W), fh = static_cast<float>(H);
        for (auto& b : d) {
            b.x0 = std::clamp(b.x0 + ox, 0.f, fw);
            b.x1 = std::clamp(b.x1 + ox, 0.f, fw);
            b.y0 = std::clamp(b.y0 + oy, 0.f, fh);
            b.y1 = std::clamp(b.y1 + oy, 0.f, fh);
        }
        if (!(w == full)) {
            const int ov = overlap_px(w, windows);
            if (ov > 0) {
                constexpr float edge = 3.f;
                const float fx0 = static_cast<float>(w.x0), fy0 = static_cast<float>(w.y0);
                const float fx1 = static_cast<float>(w.x1), fy1 = static_cast<float>(w.y1);
                std::erase_if(d, [&](const Detection& b) {
                    const bool cut = (w.x0 > 0 && b.x0 <= fx0 + edge) || (w.y0 > 0 && b.y0 <= fy0 + edge) ||
                                     (w.x1 < W && b.x1 >= fx1 - edge) || (w.y1 < H && b.y1 >= fy1 - edge);
                    return cut && std::max(b.x1 - b.x0, b.y1 - b.y0) < static_cast<float>(ov);
                });
            }
        }
        auto k = nms(std::move(d), nms_iou);
        all.insert(all.end(), k.begin(), k.end());
    }
    if (windows.size() > 1) all = merge_duplicates(std::move(all), plan.merge_iou, plan.merge_ios);
    return all;
}

}  // namespace citylens::advanced_vision
