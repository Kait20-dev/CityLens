#pragma once

#include "visibility/visibility_analyzer.hpp"

#include <cstdint>
#include <vector>

namespace citylens {

struct VisibilityThresholds {
    double low_light_luma = 40.0;
    double overexposure_luma = 220.0;
    double overexposure_pixel_ratio = 0.50;
    double blur_gradient = 8.0;
    double occlusion_block_std = 6.0;
    double occlusion_block_gradient = 4.0;
    double occlusion_ratio = 0.35;
    double frozen_frame_diff = 1.5;
    double blind_coverage_threshold = 0.20;
    std::uint32_t grid_cols = 8;
    std::uint32_t grid_rows = 8;
};

class FrameVisibilityAnalyzer final : public VisibilityAnalyzer {
public:
    explicit FrameVisibilityAnalyzer(VisibilityThresholds thresholds = {});

    VisibilityAssessment assess(std::optional<FrameView> frame) override;

private:
    VisibilityThresholds thresholds_;
    std::vector<std::uint8_t> prev_luma_;
    std::uint32_t prev_width_ = 0;
    std::uint32_t prev_height_ = 0;
};

}  // namespace citylens
