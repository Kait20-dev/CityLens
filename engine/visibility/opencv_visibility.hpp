#pragma once

#include "vision/observation_image.hpp"

#include <array>

namespace citylens::vision {

// Projects normalized image coordinates onto a calibrated ground plane.
using GroundProjection = std::array<double, 9>;

class OpenCvVisibility final : public VisibilityAnalyzer {
public:
    explicit OpenCvVisibility(bool live, std::optional<GroundProjection> projection = {});
    void set_zones(const std::vector<Zone>& zones);
    VisibilityAssessment assess(std::optional<FrameView> frame) override;
    const cv::Mat& problem_mask() const { return problem_; }

private:
    bool live_;
    std::optional<GroundProjection> projection_;
    cv::Mat roi_;
    cv::Mat problem_;
    cv::Mat reference_;
    cv::Mat reference_gray_;
    cv::Mat previous_;
    cv::Mat window_;
    cv::Mat bad_;
    std::optional<double> last_sample_;
    double repeat_seconds_ = 0;
    double moving_seconds_ = 0;
    double pending_seconds_ = 0;
    VisibilityStatus status_ = VisibilityStatus::unknown;
    VisibilityStatus pending_ = VisibilityStatus::unknown;
    VisibilityAssessment latest_{VisibilityStatus::unknown, {}, {}, {}};
};

}  // namespace citylens::vision
