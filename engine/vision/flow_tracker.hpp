#pragma once

#include "vision/tracker.hpp"

#include <array>
#include <cstdint>
#include <vector>

namespace citylens {

struct AppearanceSignature {
    std::array<double, 6> top_bottom_rgb{};  // [top_r, top_g, top_b, bot_r, bot_g, bot_b] in 0..1
    bool valid = false;
};

struct Detection {
    ObjectClass object_class = ObjectClass::person;
    double confidence = 1.0;
    BoundingBox bbox{};
    AppearanceSignature appearance{};
};

struct CountingLine {
    Point a{0.0, 0.5};
    Point b{1.0, 0.5};
    double hysteresis = 0.01;
};

struct FlowTrackerConfig {
    double iou_threshold = 0.15;
    double max_center_dist_factor = 1.5;
    double max_appearance_dist = 0.42;
    double velocity_ema = 0.40;
    double appearance_ema = 0.25;
    int max_age = 45;
    int max_display_age = 3;
    int min_hits = 2;
    double zone_area_m2 = 60.0;
};

struct FlowStats {
    std::uint64_t crossings_in = 0;
    std::uint64_t crossings_out = 0;
    std::uint64_t active_tracks = 0;
    double density_per_m2 = 0.0;
};

class FlowTracker {
public:
    explicit FlowTracker(CountingLine line = {}, FlowTrackerConfig config = {});

    std::vector<TrackedObject> update(const std::vector<Detection>& detections,
                                      double dt_seconds = 0.0);

    FlowStats stats() const;

private:
    struct TrackState {
        std::uint64_t id = 0;
        ObjectClass object_class = ObjectClass::person;
        double confidence = 0.0;
        BoundingBox bbox{};
        Point velocity{0.0, 0.0};
        AppearanceSignature appearance{};
        int age = 0;
        int hits = 0;
        int last_side = 0;
        bool counted_in = false;
        bool counted_out = false;
    };

    CountingLine line_;
    FlowTrackerConfig config_;
    std::uint64_t next_id_ = 1;
    std::vector<TrackState> tracks_;
    std::uint64_t crossings_in_ = 0;
    std::uint64_t crossings_out_ = 0;

    int point_side(Point p) const;
};

}  // namespace citylens
