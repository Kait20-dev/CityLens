#include "vision/crosswalk_detector.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

namespace citylens {

namespace {

inline double luma_at(const FrameView& f, std::uint32_t x, std::uint32_t y) {
    const std::byte* p = f.pixels.data() + static_cast<std::size_t>(y) * f.row_stride +
                         static_cast<std::size_t>(x) * 3U;
    return 0.299 * static_cast<double>(std::to_integer<std::uint8_t>(p[0])) +
           0.587 * static_cast<double>(std::to_integer<std::uint8_t>(p[1])) +
           0.114 * static_cast<double>(std::to_integer<std::uint8_t>(p[2]));
}

}  // namespace

CrosswalkEstimate CrosswalkDetector::detect(const FrameView& frame) const {
    CrosswalkEstimate fallback;
    fallback.found = false;
    fallback.confidence = 0.0;
    fallback.zone_polygon = {Point{0.2, 0.45}, Point{0.8, 0.45}, Point{0.85, 0.78}, Point{0.15, 0.78}};
    fallback.counting_line = CountingLine{Point{0.48, 0.35}, Point{0.52, 0.85}, 0.01};

    if (frame.width < 32 || frame.height < 32 ||
        frame.row_stride < static_cast<std::size_t>(frame.width) * 3U) {
        return fallback;
    }

    const std::uint32_t w = frame.width;
    const std::uint32_t h = frame.height;
    const std::uint32_t step = std::max<std::uint32_t>(1, w / 320);

    const std::uint32_t cols = 16;
    const std::uint32_t rows = 12;
    std::vector<double> cell_score(static_cast<std::size_t>(cols) * rows, 0.0);

    // Evaluate zebra stripe alternation score per grid cell (ignore top 25% sky/buildings).
    for (std::uint32_t r = 3; r < rows; ++r) {
        const std::uint32_t y0 = (r * h) / rows;
        const std::uint32_t y1 = ((r + 1U) * h) / rows;
        for (std::uint32_t c = 0; c < cols; ++c) {
            const std::uint32_t x0 = (c * w) / cols;
            const std::uint32_t x1 = ((c + 1U) * w) / cols;

            double sum = 0.0;
            double sq_sum = 0.0;
            std::size_t cnt = 0;
            for (std::uint32_t y = y0; y < y1; y += step) {
                for (std::uint32_t x = x0; x < x1; x += step) {
                    const double v = luma_at(frame, x, y);
                    sum += v;
                    sq_sum += v * v;
                    ++cnt;
                }
            }
            if (cnt < 8) continue;
            const double mean = sum / static_cast<double>(cnt);
            const double var = std::max(0.0, (sq_sum / static_cast<double>(cnt)) - mean * mean);
            const double stddev = std::sqrt(var);

            // Count bright-dark transitions along horizontal and vertical scanlines.
            std::size_t transitions = 0;
            std::size_t bright_cnt = 0;
            const double hi_thr = mean + 14.0;
            const double lo_thr = mean - 6.0;
            for (std::uint32_t y = y0; y < y1; y += step * 2U) {
                int prev_state = 0;
                for (std::uint32_t x = x0; x < x1; x += step) {
                    const double v = luma_at(frame, x, y);
                    if (v > hi_thr) ++bright_cnt;
                    const int st = (v > hi_thr) ? 1 : ((v < lo_thr) ? -1 : prev_state);
                    if (st != 0 && prev_state != 0 && st != prev_state) {
                        ++transitions;
                    }
                    if (st != 0) prev_state = st;
                }
            }

            // Zebra markings have strong contrast (stddev >= 18), multiple alternating bars, and light asphalt background.
            if (stddev >= 18.0 && mean >= 70.0 && mean <= 220.0 && transitions >= 4) {
                const double bright_ratio = static_cast<double>(bright_cnt) / static_cast<double>(cnt);
                if (bright_ratio >= 0.12 && bright_ratio <= 0.65) {
                    cell_score[static_cast<std::size_t>(r) * cols + c] =
                        stddev * static_cast<double>(std::min<std::size_t>(transitions, 24));
                }
            }
        }
    }

    // Find peak cell and gather connected 8-neighborhood of strong cells.
    double max_s = 0.0;
    std::uint32_t best_r = 0, best_c = 0;
    for (std::uint32_t r = 3; r < rows; ++r) {
        for (std::uint32_t c = 0; c < cols; ++c) {
            const double s = cell_score[static_cast<std::size_t>(r) * cols + c];
            if (s > max_s) {
                max_s = s;
                best_r = r;
                best_c = c;
            }
        }
    }

    if (max_s < 120.0) {
        return fallback;
    }

    const double thr = max_s * 0.25;
    std::uint32_t min_r = best_r, max_r = best_r, min_c = best_c, max_c = best_c;
    // Expand region horizontally/vertically around peak
    bool changed = true;
    std::vector<bool> in_region(static_cast<std::size_t>(cols) * rows, false);
    in_region[static_cast<std::size_t>(best_r) * cols + best_c] = true;
    while (changed) {
        changed = false;
        for (std::uint32_t r = 3; r < rows; ++r) {
            for (std::uint32_t c = 0; c < cols; ++c) {
                const std::size_t idx = static_cast<std::size_t>(r) * cols + c;
                if (in_region[idx] || cell_score[idx] < thr) continue;
                bool adj = false;
                for (int dr = -1; dr <= 1; ++dr) {
                    for (int dc = -1; dc <= 1; ++dc) {
                        const int nr = static_cast<int>(r) + dr;
                        const int nc = static_cast<int>(c) + dc;
                        if (nr >= 3 && nr < static_cast<int>(rows) && nc >= 0 && nc < static_cast<int>(cols)) {
                            if (in_region[static_cast<std::size_t>(nr) * cols + static_cast<std::size_t>(nc)]) {
                                adj = true;
                            }
                        }
                    }
                }
                if (adj) {
                    in_region[idx] = true;
                    min_r = std::min(min_r, r);
                    max_r = std::max(max_r, r);
                    min_c = std::min(min_c, c);
                    max_c = std::max(max_c, c);
                    changed = true;
                }
            }
        }
    }

    const double x0 = static_cast<double>(min_c) / static_cast<double>(cols);
    const double x1 = static_cast<double>(max_c + 1U) / static_cast<double>(cols);
    const double y0 = static_cast<double>(min_r) / static_cast<double>(rows);
    const double y1 = static_cast<double>(max_r + 1U) / static_cast<double>(rows);

    const double cx = (x0 + x1) * 0.5;
    const double cy = (y0 + y1) * 0.5;
    const double span_x = x1 - x0;
    const double span_y = y1 - y0;

    // Place counting line across the shorter axis through the crosswalk center
    CountingLine line;
    if (span_x >= span_y) {
        line = CountingLine{Point{cx, std::max(0.05, y0 - 0.03)}, Point{cx, std::min(0.95, y1 + 0.03)}, 0.01};
    } else {
        line = CountingLine{Point{std::max(0.05, x0 - 0.03), cy}, Point{std::min(0.95, x1 + 0.03), cy}, 0.01};
    }

    CrosswalkEstimate out;
    out.found = true;
    out.confidence = std::min(1.0, max_s / 600.0);
    out.zone_polygon = {Point{x0, y0}, Point{x1, y0}, Point{x1, y1}, Point{x0, y1}};
    out.counting_line = line;
    return out;
}

}  // namespace citylens
