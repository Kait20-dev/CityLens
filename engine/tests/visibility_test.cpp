#include "visibility/frame_visibility_analyzer.hpp"

#include <algorithm>
#include <cassert>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace {

using namespace citylens;

FrameView make_frame(std::vector<std::byte>& buffer, std::uint32_t w, std::uint32_t h,
                     std::uint8_t r, std::uint8_t g, std::uint8_t b) {
    buffer.resize(static_cast<std::size_t>(w) * h * 3U);
    for (std::size_t i = 0; i < static_cast<std::size_t>(w) * h; ++i) {
        buffer[i * 3U + 0] = static_cast<std::byte>(r);
        buffer[i * 3U + 1] = static_cast<std::byte>(g);
        buffer[i * 3U + 2] = static_cast<std::byte>(b);
    }
    return FrameView{
        .pixels = buffer,
        .width = w,
        .height = h,
        .row_stride = static_cast<std::size_t>(w) * 3U,
        .timestamp = std::chrono::sys_time<std::chrono::milliseconds>{},
        .source_time_ms = 0.0,
    };
}

bool has_issue(const VisibilityAssessment& a, VisibilityIssue issue) {
    return std::find(a.issues.begin(), a.issues.end(), issue) != a.issues.end();
}

}  // namespace

int main() {
    FrameVisibilityAnalyzer analyzer;

    // 1. Offline / signal lost when frame is nullopt.
    {
        auto res = analyzer.assess(std::nullopt);
        assert(res.status == VisibilityStatus::offline);
        assert(!res.coverage.has_value());
        assert(has_issue(res, VisibilityIssue::signal_lost));
    }

    // 2. Healthy textured frame.
    {
        std::vector<std::byte> buf;
        auto frame = make_frame(buf, 64, 64, 120, 120, 120);
        // Add checkerboard texture so gradient and std are high.
        for (std::uint32_t y = 0; y < 64; ++y) {
            for (std::uint32_t x = 0; x < 64; ++x) {
                const std::uint8_t v = ((x + y) % 2 == 0) ? 80 : 180;
                const std::size_t idx = (static_cast<std::size_t>(y) * 64 + x) * 3U;
                buf[idx] = buf[idx + 1] = buf[idx + 2] = static_cast<std::byte>(v);
            }
        }
        auto res = analyzer.assess(frame);
        assert(res.status == VisibilityStatus::healthy);
        assert(res.coverage.has_value() && *res.coverage > 0.99);
        assert(res.issues.empty());
        assert(res.blind_zones.empty());

        // 3. Frozen frame when exact same frame is passed again.
        auto frozen = analyzer.assess(frame);
        assert(frozen.status == VisibilityStatus::degraded);
        assert(has_issue(frozen, VisibilityIssue::frozen_frame));
    }

    // 4. Low light + occlusion + blind on all-black frame.
    {
        FrameVisibilityAnalyzer dark_analyzer;
        std::vector<std::byte> buf;
        auto frame = make_frame(buf, 64, 64, 5, 5, 5);
        auto res = dark_analyzer.assess(frame);
        assert(res.status == VisibilityStatus::blind);
        assert(res.coverage.has_value() && *res.coverage == 0.0);
        assert(has_issue(res, VisibilityIssue::low_light));
        assert(has_issue(res, VisibilityIssue::occlusion));
        assert(!res.blind_zones.empty());
    }

    // 5. Overexposure on all-white frame.
    {
        FrameVisibilityAnalyzer bright_analyzer;
        std::vector<std::byte> buf;
        auto frame = make_frame(buf, 64, 64, 250, 250, 250);
        auto res = bright_analyzer.assess(frame);
        assert(res.status == VisibilityStatus::blind);
        assert(has_issue(res, VisibilityIssue::overexposure));
    }

    return 0;
}
