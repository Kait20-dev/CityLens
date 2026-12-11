#include "vision/flow_tracker.hpp"

#include <cmath>
#include <iostream>
#include <vector>

using namespace citylens;

#define CHECK(cond)                                                                         \
    do {                                                                                    \
        if (!(cond)) {                                                                      \
            std::cerr << "CHECK failed at line " << __LINE__ << ": " << #cond << std::endl; \
            return 1;                                                                       \
        }                                                                                   \
    } while (false)

int main() {
    CountingLine line{Point{0.0, 0.5}, Point{1.0, 0.5}, 0.01};
    FlowTrackerConfig cfg;
    cfg.min_hits = 2;
    cfg.max_age = 10;
    cfg.max_display_age = 3;
    cfg.zone_area_m2 = 50.0;

    FlowTracker tracker(line, cfg);

    AppearanceSignature red_jacket{{0.9, 0.1, 0.1, 0.2, 0.2, 0.3}, true};
    AppearanceSignature blue_jacket{{0.1, 0.2, 0.9, 0.2, 0.2, 0.2}, true};

    // Frame 1: person A (red) above line, person B (blue) near x=0.6
    auto t1 = tracker.update({
        Detection{ObjectClass::person, 0.9, BoundingBox{Point{0.40, 0.35}, 0.08, 0.12}, red_jacket},
        Detection{ObjectClass::person, 0.9, BoundingBox{Point{0.60, 0.40}, 0.08, 0.12}, blue_jacket},
    }, 0.1);
    CHECK(t1.empty());

    // Frame 2: both confirmed
    auto t2 = tracker.update({
        Detection{ObjectClass::person, 0.92, BoundingBox{Point{0.40, 0.40}, 0.08, 0.12}, red_jacket},
        Detection{ObjectClass::person, 0.92, BoundingBox{Point{0.60, 0.40}, 0.08, 0.12}, blue_jacket},
    }, 0.1);
    CHECK(t2.size() == 2);
    const std::string red_id = t2[0].track_id;
    const std::string blue_id = t2[1].track_id;

    // Frame 3: brief occlusion on both (0 detections), both predicted & held smoothly
    auto t3 = tracker.update({}, 0.1);
    CHECK(t3.size() == 2);

    // Frame 4: red moves down across line, blue shifts left -> Appearance Re-ID keeps exact IDs!
    auto t4 = tracker.update({
        Detection{ObjectClass::person, 0.95, BoundingBox{Point{0.40, 0.55}, 0.08, 0.12}, red_jacket},
        Detection{ObjectClass::person, 0.95, BoundingBox{Point{0.55, 0.40}, 0.08, 0.12}, blue_jacket},
    }, 0.1);
    CHECK(t4.size() == 2);
    CHECK(t4[0].track_id == red_id);
    CHECK(t4[1].track_id == blue_id);

    auto st = tracker.stats();
    CHECK(st.crossings_in == 1);
    CHECK(st.crossings_out == 0);
    CHECK(st.active_tracks == 2);

    std::cout << "FlowTracker Re-ID OK: red=" << red_id << " blue=" << blue_id
              << " in=" << st.crossings_in << " active=" << st.active_tracks << std::endl;
    return 0;
}
