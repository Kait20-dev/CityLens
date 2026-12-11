#pragma once

#include "common/frame.hpp"
#include "vision/flow_tracker.hpp"

#include <array>

namespace citylens {

struct CrosswalkEstimate {
    bool found = false;
    double confidence = 0.0;
    std::array<Point, 4> zone_polygon{};
    CountingLine counting_line{};
};

class CrosswalkDetector {
public:
    CrosswalkEstimate detect(const FrameView& frame) const;
};

}  // namespace citylens
