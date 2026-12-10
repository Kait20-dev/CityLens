#pragma once

#include "visibility/visibility_analyzer.hpp"
#include "vision/tracker.hpp"

#include <deque>
#include <map>
#include <memory>
#include <string_view>

namespace citylens::vision {

struct Detection {
    ObjectClass object_class;
    double confidence;
    BoundingBox bbox;
};

struct TrackSample {
    Point ground;
    double time_sec;
};

struct Track {
    TrackedObject object;
    std::deque<TrackSample> trajectory;
    Point velocity{};
};

Point ground_point(const BoundingBox& box);
std::string_view class_name(ObjectClass value);

// Один экземпляр на сессию. Возвращает только треки с детекцией текущего кадра.
class MotionTracker {
public:
    MotionTracker(double new_track_confidence, double lost_seconds);
    std::vector<Track> update(const std::vector<Detection>& detections, double time_sec);

private:
    double new_track_confidence_;
    double lost_seconds_;
    std::uint64_t next_id_ = 1;
    std::vector<Track> active_;
};

struct GroundMask {
    std::size_t width;
    std::size_t height;
    std::vector<std::uint8_t> pixels;
    bool contains(Point point) const;
};

struct Zone {
    std::string id;
    bool line;
    std::vector<Point> points;
    std::shared_ptr<const GroundMask> mask{};
};
void validate_zones(const std::vector<Zone>& zones);

enum class Quality { valid, degraded, unavailable };
std::string_view quality_name(Quality value);

struct Occupancy {
    std::string zone_id;
    std::optional<int> people;
    Quality quality;
};

struct Crossing {
    std::string zone_id;
    std::string track_id;
    ObjectClass object_class;
    double confidence;
    bool forward;
    double time_sec;
    Quality quality;
};

struct SceneResult {
    std::vector<Occupancy> occupancy;
    std::vector<Crossing> crossings;
    std::map<ObjectClass, int> active_objects;
};

class SceneAnalyzer {
public:
    SceneAnalyzer(double line_deadband, double max_gap_seconds, bool allow_unknown);
    SceneResult update(const std::vector<Track>& tracks, const std::vector<Zone>& zones,
                       const VisibilityAssessment& visibility, double time_sec);

private:
    struct LineState {
        int side;
        Point anchor;
        double anchor_time;
        double last_seen;
        Point start;
        Point end;
    };
    double deadband_;
    double max_gap_;
    bool allow_unknown_;
    std::map<std::pair<std::string, std::string>, LineState> lines_;
};

}  // namespace citylens::vision
