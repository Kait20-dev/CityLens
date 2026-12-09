#pragma once

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>

namespace citylens {

// Пиксели RGB8 принадлежат вызывающему коду и действительны на время вызова.
struct FrameView {
    std::span<const std::byte> pixels;
    std::uint32_t width;
    std::uint32_t height;
    std::size_t row_stride;
    std::chrono::sys_time<std::chrono::milliseconds> timestamp;
    std::optional<double> source_time_ms;
};

struct Point {
    double x;
    double y;
};

}  // namespace citylens
