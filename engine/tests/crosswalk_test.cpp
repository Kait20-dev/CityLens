#include "vision/crosswalk_detector.hpp"

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <vector>

using namespace citylens;

int main() {
    const uint32_t w = 320, h = 180;
    std::vector<std::byte> buf(static_cast<size_t>(w) * h * 3U);

    // Paint asphalt background (90, 90, 95) and synthetic zebra crosswalk in lower half (y=100..150, x=60..260)
    for (uint32_t y = 0; y < h; ++y) {
        for (uint32_t x = 0; x < w; ++x) {
            uint8_t r = 90, g = 90, b = 95;
            if (y >= 100 && y <= 150 && x >= 60 && x <= 260) {
                if (((x - 60) / 10) % 2 == 0) {
                    r = g = b = 225;
                }
            }
            const size_t idx = (static_cast<size_t>(y) * w + x) * 3U;
            buf[idx] = std::byte{r};
            buf[idx + 1] = std::byte{g};
            buf[idx + 2] = std::byte{b};
        }
    }

    FrameView fv{buf, w, h, w * 3U, std::chrono::sys_time<std::chrono::milliseconds>{}, 0.0};
    CrosswalkDetector detector;
    auto est = detector.detect(fv);

    if (!est.found || est.confidence < 0.3) {
        std::cerr << "Crosswalk not detected! found=" << est.found << " conf=" << est.confidence
                  << std::endl;
        return 1;
    }

    std::cout << "CrosswalkDetector OK: conf=" << est.confidence
              << " line=(" << est.counting_line.a.x << "," << est.counting_line.a.y
              << ")->(" << est.counting_line.b.x << "," << est.counting_line.b.y << ")"
              << std::endl;
    return 0;
}
