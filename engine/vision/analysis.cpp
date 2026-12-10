#include "vision/analysis.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <set>
#include <stdexcept>

namespace citylens::vision {
namespace {

double distance(Point a, Point b) {
    return std::hypot(a.x - b.x, a.y - b.y);
}

double overlap(const BoundingBox& a, const BoundingBox& b) {
    const auto width = std::max(0.0, std::min(a.origin.x + a.width, b.origin.x + b.width) -
                                      std::max(a.origin.x, b.origin.x));
    const auto height = std::max(0.0, std::min(a.origin.y + a.height, b.origin.y + b.height) -
                                       std::max(a.origin.y, b.origin.y));
    const auto intersection = width * height;
    return intersection / std::max(1e-12, a.width * a.height + b.width * b.height - intersection);
}

double cross(Point a, Point b, Point p) {
    return (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x);
}

bool on_segment(Point a, Point b, Point p) {
    constexpr double eps = 1e-9;
    return std::abs(cross(a, b, p)) <= eps &&
           p.x >= std::min(a.x, b.x) - eps && p.x <= std::max(a.x, b.x) + eps &&
           p.y >= std::min(a.y, b.y) - eps && p.y <= std::max(a.y, b.y) + eps;
}

bool intersects(Point a, Point b, Point c, Point d) {
    const auto x = cross(a, b, c);
    const auto y = cross(a, b, d);
    const auto u = cross(c, d, a);
    const auto v = cross(c, d, b);
    return (((x < 0 && y > 0) || (x > 0 && y < 0)) &&
            ((u < 0 && v > 0) || (u > 0 && v < 0))) ||
           on_segment(a, b, c) || on_segment(a, b, d) ||
           on_segment(c, d, a) || on_segment(c, d, b);
}

bool inside(const std::vector<Point>& polygon, Point p) {
    bool result = false;
    for (std::size_t i = 0; i < polygon.size(); ++i) {
        const auto a = polygon[i];
        const auto b = polygon[(i + 1) % polygon.size()];
        if (on_segment(a, b, p)) {
            return true;
        }
        if ((a.y > p.y) != (b.y > p.y) && p.x < a.x + (b.x - a.x) * (p.y - a.y) / (b.y - a.y)) {
            result = !result;
        }
    }
    return result;
}

bool masked(const Zone& zone, const std::vector<Point>& polygon) {
    if (polygon.size() < 3) {
        return false;
    }
    if (std::any_of(zone.points.begin(), zone.points.end(), [&](Point p) { return inside(polygon, p); })) {
        return true;
    }
    if (!zone.line && std::any_of(polygon.begin(), polygon.end(), [&](Point p) { return inside(zone.points, p); })) {
        return true;
    }
    const auto edges = zone.line ? 1 : zone.points.size();
    for (std::size_t i = 0; i < edges; ++i) {
        for (std::size_t j = 0; j < polygon.size(); ++j) {
            if (intersects(zone.points[i], zone.points[(i + 1) % zone.points.size()],
                           polygon[j], polygon[(j + 1) % polygon.size()])) {
                return true;
            }
        }
    }
    return false;
}

Quality observation_quality(const Zone& zone, const VisibilityAssessment& visibility, bool allow_unknown) {
    if (visibility.status == VisibilityStatus::blind || visibility.status == VisibilityStatus::offline ||
        (visibility.status == VisibilityStatus::unknown && !allow_unknown) ||
        std::any_of(visibility.blind_zones.begin(), visibility.blind_zones.end(),
                    [&](const auto& polygon) { return masked(zone, polygon); })) {
        return Quality::unavailable;
    }
    return visibility.status == VisibilityStatus::healthy ? Quality::valid : Quality::degraded;
}

}  // namespace

Point ground_point(const BoundingBox& box) {
    return {box.origin.x + box.width / 2, box.origin.y + box.height};
}

std::string_view class_name(ObjectClass value) {
    constexpr std::array names{"person", "car", "bus", "truck", "bicycle", "motorcycle", "other"};
    return names.at(static_cast<std::size_t>(value));
}

std::string_view quality_name(Quality value) {
    constexpr std::array names{"valid", "degraded", "unavailable"};
    return names.at(static_cast<std::size_t>(value));
}

MotionTracker::MotionTracker(double new_track_confidence, double lost_seconds)
    : new_track_confidence_(new_track_confidence), lost_seconds_(lost_seconds) {}

std::vector<Track> MotionTracker::update(const std::vector<Detection>& detections, double time_sec) {
    std::erase_if(active_, [&](const Track& track) {
        return time_sec - track.trajectory.back().time_sec > lost_seconds_;
    });
    struct Match {
        double cost;
        std::size_t track;
        std::size_t detection;
    };
    std::vector<Match> matches;
    for (std::size_t i = 0; i < active_.size(); ++i) {
        const auto& track = active_[i];
        const auto dt = std::max(0.0, time_sec - track.trajectory.back().time_sec);
        auto box = track.object.bbox;
        box.origin.x += track.velocity.x * dt;
        box.origin.y += track.velocity.y * dt;
        for (std::size_t j = 0; j < detections.size(); ++j) {
            const auto& detection = detections[j];
            if (track.object.object_class != detection.object_class) {
                continue;
            }
            const auto iou = overlap(box, detection.bbox);
            const auto gap = distance(ground_point(box), ground_point(detection.bbox));
            const auto limit = std::clamp(std::hypot(box.width, box.height) * 0.6 + dt * 0.12, 0.025, 0.20);
            if (iou >= 0.1 || gap < limit) {
                matches.push_back({1.0 - iou + gap / limit, i, j});
            }
        }
    }
    std::stable_sort(matches.begin(), matches.end(), [](const auto& a, const auto& b) {
        return a.cost < b.cost;
    });

    std::vector<bool> used_track(active_.size());
    std::vector<bool> used_detection(detections.size());
    std::vector<Track> visible;
    for (const auto& match : matches) {
        if (used_track[match.track] || used_detection[match.detection]) {
            continue;
        }
        used_track[match.track] = used_detection[match.detection] = true;
        auto& track = active_[match.track];
        const auto& candidate = detections[match.detection];
        const auto previous = track.trajectory.back();
        const auto point = ground_point(candidate.bbox);
        const auto dt = time_sec - previous.time_sec;
        if (dt > 0.001) {
            track.velocity.x = 0.65 * (point.x - previous.ground.x) / dt + 0.35 * track.velocity.x;
            track.velocity.y = 0.65 * (point.y - previous.ground.y) / dt + 0.35 * track.velocity.y;
        }
        track.object.bbox = candidate.bbox;
        track.object.confidence = candidate.confidence;
        track.trajectory.push_back({point, time_sec});
        if (track.trajectory.size() > 32) {
            track.trajectory.pop_front();
        }
        visible.push_back(track);
    }
    for (std::size_t j = 0; j < detections.size(); ++j) {
        const auto& detection = detections[j];
        if (!used_detection[j] && detection.confidence >= new_track_confidence_ && active_.size() < 1024) {
            Track track;
            track.object = {std::to_string(next_id_++), detection.object_class,
                            detection.confidence, detection.bbox, std::nullopt};
            track.trajectory.push_back({ground_point(detection.bbox), time_sec});
            visible.push_back(track);
            active_.push_back(std::move(track));
        }
    }
    return visible;
}

bool GroundMask::contains(Point point) const {
    if (!(point.x >= 0 && point.x <= 1 && point.y >= 0 && point.y <= 1)) {
        return false;
    }
    const auto x = static_cast<std::size_t>(std::llround(point.x * (width - 1)));
    const auto y = static_cast<std::size_t>(std::llround(point.y * (height - 1)));
    return pixels[y * width + x] != 0;
}

void validate_zones(const std::vector<Zone>& zones) {
    std::set<std::string> ids;
    for (const auto& zone : zones) {
        if (zone.mask && (zone.line || !zone.mask->width || !zone.mask->height ||
                          zone.mask->pixels.size() / zone.mask->width != zone.mask->height ||
                          zone.mask->pixels.size() % zone.mask->width != 0)) {
            throw std::invalid_argument("Invalid occupancy mask");
        }
        if (zone.id.empty() || !ids.insert(zone.id).second ||
            (zone.line ? zone.points.size() != 2 : zone.points.size() < 3) ||
            zone.points.size() > 256) {
            throw std::invalid_argument("Invalid zone id or point count");
        }
        double area = 0;
        for (std::size_t i = 0; i < zone.points.size(); ++i) {
            const auto a = zone.points[i];
            const auto b = zone.points[(i + 1) % zone.points.size()];
            if (!(a.x >= 0 && a.x <= 1 && a.y >= 0 && a.y <= 1) || distance(a, b) < 1e-8) {
                throw std::invalid_argument("Zone points must be distinct and normalized");
            }
            area += a.x * b.y - a.y * b.x;
        }
        if (!zone.line && std::abs(area) < 1e-8) {
            throw std::invalid_argument("Zone polygon area is zero");
        }
    }
}

SceneAnalyzer::SceneAnalyzer(double line_deadband, double max_gap_seconds, bool allow_unknown)
    : deadband_(line_deadband), max_gap_(max_gap_seconds), allow_unknown_(allow_unknown) {}

SceneResult SceneAnalyzer::update(const std::vector<Track>& tracks, const std::vector<Zone>& zones,
                                  const VisibilityAssessment& visibility, double time_sec) {
    std::erase_if(lines_, [&](const auto& entry) { return time_sec - entry.second.last_seen > max_gap_; });
    SceneResult result;
    for (const auto& track : tracks) {
        ++result.active_objects[track.object.object_class];
    }
    for (const auto& zone : zones) {
        const auto quality = observation_quality(zone, visibility, allow_unknown_);
        if (!zone.line) {
            std::optional<int> people;
            if (quality != Quality::unavailable) {
                people = static_cast<int>(std::count_if(tracks.begin(), tracks.end(), [&](const Track& track) {
                    const auto foot = ground_point(track.object.bbox);
                    return track.object.object_class == ObjectClass::person &&
                           (zone.mask ? zone.mask->contains(foot) : inside(zone.points, foot));
                }));
            }
            result.occupancy.push_back({zone.id, people, quality});
            continue;
        }
        const auto a = zone.points[0];
        const auto b = zone.points[1];
        std::erase_if(lines_, [&](const auto& entry) {
            const auto& state = entry.second;
            return entry.first.first == zone.id &&
                   (quality == Quality::unavailable ||
                    distance(state.start, a) > 1e-9 || distance(state.end, b) > 1e-9);
        });
        if (quality == Quality::unavailable) {
            continue;
        }
        const auto length = distance(a, b);
        for (const auto& track : tracks) {
            const auto point = ground_point(track.object.bbox);
            const auto signed_distance = cross(a, b, point) / length;
            const auto side = signed_distance > deadband_ ? 1 : signed_distance < -deadband_ ? -1 : 0;
            const auto key = std::pair(zone.id, track.object.track_id);
            auto it = lines_.find(key);
            if (side == 0) {
                if (it != lines_.end()) {
                    it->second.last_seen = time_sec;
                }
                continue;
            }
            if (it != lines_.end() && it->second.side != side && intersects(a, b, it->second.anchor, point)) {
                const auto& state = it->second;
                const auto previous_distance = cross(a, b, state.anchor) / length;
                const auto fraction = std::abs(previous_distance) /
                                      (std::abs(previous_distance) + std::abs(signed_distance));
                result.crossings.push_back({zone.id, track.object.track_id, track.object.object_class,
                    track.object.confidence, side > 0, std::lerp(state.anchor_time, time_sec, fraction), quality});
            }
            lines_.insert_or_assign(key, LineState{side, point, time_sec, time_sec, a, b});
        }
    }
    return result;
}

}  // namespace citylens::vision
