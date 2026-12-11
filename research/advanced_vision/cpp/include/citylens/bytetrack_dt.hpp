// ByteTrackDt — C++ port of research/advanced_vision/citylens_vision/tracker.py.
//
// Session-scoped multi-object tracker: one instance per camera session, integer ids that
// carry no identity, no appearance features. Driven by real timestamps (seconds), so
// skipped frames and Adaptive FPS need no special handling. Behaviour is pinned to the
// Python reference by tools/compare_cpp_tracker.py.
#pragma once

#include "citylens/vision_adapter.hpp"

#include <array>
#include <vector>

namespace citylens::advanced_vision {

struct TrackerConfig {
    double high_thr = 0.45, low_thr = 0.12, new_track_thr = 0.5;
    double match_iou_min = 0.10, low_match_iou = 0.4, recover_iou = 0.3;
    double max_lost_s = 1.5;
    int confirm_hits = 2;
    double confirm_window_s = 1.0;
    double accel_rel = 1.5, meas_rel = 0.06;
    double max_speed_rel = 3.0, max_jump_rel = 0.5;  // physical gate, box heights (per second)
    double max_reach_gap_s = -1.0;                    // cap on the time term; < 0 = no cap
};

struct TrackOut {
    int id;
    ClassId cls;
    float score;
    float x0, y0, x1, y1;  // the detection matched in this frame, never a pure prediction
};

class ByteTrackDt {
public:
    explicit ByteTrackDt(TrackerConfig cfg = {}) : cfg_(cfg) {}
    // timestamps must be non-decreasing within a session; throws std::invalid_argument otherwise
    std::vector<TrackOut> update(const std::vector<Detection>& dets, double timestamp_s);
    std::size_t alive() const { return tracks_.size(); }

private:
    using Vec8 = std::array<double, 8>;
    using Mat8 = std::array<double, 64>;
    struct Track {
        int id;
        Vec8 x;
        Mat8 P;
        std::array<double, 7> votes{};
        Detection last;
        double last_t, first_t;
        float score;
        int hits = 1;
        bool confirmed = false;
        ClassId cls() const;
    };

    void predict(Track& t, double dt) const;
    void kf_update(Track& t, const Detection& d) const;
    double maha_center(const Track& t, float cx, float cy) const;
    static Detection kf_box(const Track& t);
    std::vector<double> cost(const std::vector<Track*>& tr, const std::vector<const Detection*>& d, bool use_last, double now) const;
    void apply(Track& t, const Detection& d, double now);

    TrackerConfig cfg_;
    std::vector<Track> tracks_;
    int next_id_ = 1;
    bool has_t_ = false;
    double t_ = 0;
};

// Minimum-cost assignment for a rows x cols matrix (row-major). Returns col index per row or -1.
std::vector<int> linear_assignment(const std::vector<double>& cost, int rows, int cols);

}  // namespace citylens::advanced_vision
