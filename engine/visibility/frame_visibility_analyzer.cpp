#include "visibility/frame_visibility_analyzer.hpp"

#include <algorithm>
#include <cmath>
#include <cstddef>

namespace citylens {

namespace {

inline double rgb_to_luma(std::byte r, std::byte g, std::byte b) {
    return 0.299 * static_cast<double>(std::to_integer<std::uint8_t>(r)) +
           0.587 * static_cast<double>(std::to_integer<std::uint8_t>(g)) +
           0.114 * static_cast<double>(std::to_integer<std::uint8_t>(b));
}

bool is_valid_frame(const FrameView& f) {
    if (f.width == 0 || f.height == 0) {
        return false;
    }
    const std::size_t min_row_bytes = static_cast<std::size_t>(f.width) * 3U;
    if (f.row_stride < min_row_bytes) {
        return false;
    }
    const std::size_t required_bytes =
        static_cast<std::size_t>(f.height - 1U) * f.row_stride + min_row_bytes;
    return f.pixels.size() >= required_bytes;
}

}  // namespace

FrameVisibilityAnalyzer::FrameVisibilityAnalyzer(VisibilityThresholds thresholds)
    : thresholds_(thresholds) {}

VisibilityAssessment FrameVisibilityAnalyzer::assess(std::optional<FrameView> frame) {
    if (!frame.has_value() || !is_valid_frame(*frame)) {
        prev_luma_.clear();
        prev_width_ = 0;
        prev_height_ = 0;
        return VisibilityAssessment{
            .status = VisibilityStatus::offline,
            .coverage = std::nullopt,
            .issues = {VisibilityIssue::signal_lost},
            .blind_zones = {},
        };
    }

    const FrameView& f = *frame;
    const std::uint32_t w = f.width;
    const std::uint32_t h = f.height;
    const std::size_t total_pixels = static_cast<std::size_t>(w) * static_cast<std::size_t>(h);

    std::vector<std::uint8_t> luma(total_pixels);
    double sum_luma = 0.0;
    std::size_t overexposed_pixels = 0;

    for (std::uint32_t y = 0; y < h; ++y) {
        const std::byte* row = f.pixels.data() + static_cast<std::size_t>(y) * f.row_stride;
        for (std::uint32_t x = 0; x < w; ++x) {
            const std::size_t px = static_cast<std::size_t>(x) * 3U;
            const double y_val = rgb_to_luma(row[px], row[px + 1], row[px + 2]);
            const auto y_u8 = static_cast<std::uint8_t>(std::clamp(y_val, 0.0, 255.0));
            luma[static_cast<std::size_t>(y) * w + x] = y_u8;
            sum_luma += y_val;
            if (y_val >= 245.0) {
                ++overexposed_pixels;
            }
        }
    }

    const double mean_luma = sum_luma / static_cast<double>(total_pixels);
    const double overexposed_ratio =
        static_cast<double>(overexposed_pixels) / static_cast<double>(total_pixels);

    // Check frozen frame against previous frame if dimensions match.
    bool is_frozen = false;
    if (prev_width_ == w && prev_height_ == h && prev_luma_.size() == total_pixels) {
        double sum_diff = 0.0;
        for (std::size_t i = 0; i < total_pixels; ++i) {
            sum_diff += std::abs(static_cast<int>(luma[i]) - static_cast<int>(prev_luma_[i]));
        }
        const double mean_diff = sum_diff / static_cast<double>(total_pixels);
        if (mean_diff < thresholds_.frozen_frame_diff) {
            is_frozen = true;
        }
    }
    prev_luma_ = luma;
    prev_width_ = w;
    prev_height_ = h;

    // Analyze grid blocks for sharpness (gradient) and local occlusion.
    const std::uint32_t cols = std::max<std::uint32_t>(1, std::min(thresholds_.grid_cols, w));
    const std::uint32_t rows = std::max<std::uint32_t>(1, std::min(thresholds_.grid_rows, h));

    double global_grad_sum = 0.0;
    std::size_t global_grad_count = 0;
    std::size_t occluded_blocks = 0;
    const std::size_t total_blocks = static_cast<std::size_t>(cols) * static_cast<std::size_t>(rows);
    std::vector<std::vector<Point>> blind_zones;

    for (std::uint32_t r = 0; r < rows; ++r) {
        const std::uint32_t y0 = (r * h) / rows;
        const std::uint32_t y1 = ((r + 1U) * h) / rows;
        for (std::uint32_t c = 0; c < cols; ++c) {
            const std::uint32_t x0 = (c * w) / cols;
            const std::uint32_t x1 = ((c + 1U) * w) / cols;

            double blk_sum = 0.0;
            double blk_sq_sum = 0.0;
            double blk_grad_sum = 0.0;
            std::size_t blk_pixels = 0;
            std::size_t blk_grad_count = 0;

            for (std::uint32_t y = y0; y < y1; ++y) {
                for (std::uint32_t x = x0; x < x1; ++x) {
                    const double v = static_cast<double>(luma[static_cast<std::size_t>(y) * w + x]);
                    blk_sum += v;
                    blk_sq_sum += v * v;
                    ++blk_pixels;

                    if (x + 1U < x1 && y + 1U < y1) {
                        const double vx =
                            static_cast<double>(luma[static_cast<std::size_t>(y) * w + (x + 1U)]);
                        const double vy =
                            static_cast<double>(luma[static_cast<std::size_t>(y + 1U) * w + x]);
                        const double g = std::abs(vx - v) + std::abs(vy - v);
                        blk_grad_sum += g;
                        ++blk_grad_count;
                        global_grad_sum += g;
                        ++global_grad_count;
                    }
                }
            }

            if (blk_pixels == 0) {
                continue;
            }
            const double blk_mean = blk_sum / static_cast<double>(blk_pixels);
            const double blk_var =
                std::max(0.0, (blk_sq_sum / static_cast<double>(blk_pixels)) - blk_mean * blk_mean);
            const double blk_std = std::sqrt(blk_var);
            const double blk_grad =
                blk_grad_count > 0 ? (blk_grad_sum / static_cast<double>(blk_grad_count)) : 0.0;

            const bool blk_occluded = (blk_std < thresholds_.occlusion_block_std) &&
                                      (blk_grad < thresholds_.occlusion_block_gradient);
            if (blk_occluded) {
                ++occluded_blocks;
                const double nx0 = static_cast<double>(x0) / static_cast<double>(w);
                const double ny0 = static_cast<double>(y0) / static_cast<double>(h);
                const double nx1 = static_cast<double>(x1) / static_cast<double>(w);
                const double ny1 = static_cast<double>(y1) / static_cast<double>(h);
                blind_zones.push_back({
                    Point{nx0, ny0},
                    Point{nx1, ny0},
                    Point{nx1, ny1},
                    Point{nx0, ny1},
                });
            }
        }
    }

    const double mean_grad =
        global_grad_count > 0 ? (global_grad_sum / static_cast<double>(global_grad_count)) : 0.0;
    const double occluded_ratio =
        static_cast<double>(occluded_blocks) / static_cast<double>(total_blocks);

    std::vector<VisibilityIssue> issues;
    if (mean_luma < thresholds_.low_light_luma) {
        issues.push_back(VisibilityIssue::low_light);
    }
    if (mean_luma > thresholds_.overexposure_luma ||
        overexposed_ratio > thresholds_.overexposure_pixel_ratio) {
        issues.push_back(VisibilityIssue::overexposure);
    }
    if (mean_grad < thresholds_.blur_gradient) {
        issues.push_back(VisibilityIssue::blur);
    }
    if (occluded_ratio >= thresholds_.occlusion_ratio) {
        issues.push_back(VisibilityIssue::occlusion);
    }
    if (is_frozen) {
        issues.push_back(VisibilityIssue::frozen_frame);
    }

    const double coverage = std::clamp(1.0 - occluded_ratio, 0.0, 1.0);
    VisibilityStatus status = VisibilityStatus::healthy;
    if (!issues.empty()) {
        status = (coverage <= thresholds_.blind_coverage_threshold) ? VisibilityStatus::blind
                                                                    : VisibilityStatus::degraded;
    }

    return VisibilityAssessment{
        .status = status,
        .coverage = coverage,
        .issues = std::move(issues),
        .blind_zones = std::move(blind_zones),
    };
}

}  // namespace citylens
