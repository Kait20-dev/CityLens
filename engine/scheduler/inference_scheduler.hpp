#pragma once

#include "common/frame.hpp"

namespace citylens {

enum class InferenceMode { fixed, eco, normal, boost };

struct InferenceDecision {
    bool run_inference;
    InferenceMode mode;
    double target_fps = 0;
    std::string_view reason = "external";
};

class InferenceScheduler {
public:
    virtual ~InferenceScheduler() = default;
    virtual InferenceDecision decide(FrameView frame, double target_fps, bool adaptive_fps) = 0;
};

}  // namespace citylens
