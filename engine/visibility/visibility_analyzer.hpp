#pragma once

#include "common/frame.hpp"

#include <vector>

namespace citylens {

enum class VisibilityStatus { healthy, degraded, blind, offline, unknown };
enum class VisibilityIssue { low_light, overexposure, blur, occlusion, frozen_frame, signal_lost };

struct VisibilityAssessment {
    VisibilityStatus status;
    std::optional<double> coverage;
    std::vector<VisibilityIssue> issues;
    std::vector<std::vector<Point>> blind_zones;
};

class VisibilityAnalyzer {
public:
    virtual ~VisibilityAnalyzer() = default;
    virtual VisibilityAssessment assess(std::optional<FrameView> frame) = 0;
};

}  // namespace citylens
