#include "vision/flow_tracker.hpp"

#include <algorithm>
#include <cmath>

namespace citylens {

namespace {

Point bbox_center(const BoundingBox& b) {
    return Point{b.origin.x + b.width * 0.5, b.origin.y + b.height * 0.5};
}

double compute_iou(const BoundingBox& a, const BoundingBox& b) {
    const double x1 = std::max(a.origin.x, b.origin.x);
    const double y1 = std::max(a.origin.y, b.origin.y);
    const double x2 = std::min(a.origin.x + a.width, b.origin.x + b.width);
    const double y2 = std::min(a.origin.y + a.height, b.origin.y + b.height);
    if (x2 <= x1 || y2 <= y1) {
        return 0.0;
    }
    const double inter = (x2 - x1) * (y2 - y1);
    const double area_a = a.width * a.height;
    const double area_b = b.width * b.height;
    const double uni = area_a + area_b - inter;
    return uni > 0.0 ? (inter / uni) : 0.0;
}

double appearance_distance(const AppearanceSignature& a, const AppearanceSignature& b) {
    if (!a.valid || !b.valid) {
        return 0.0;
    }
    double sum_sq = 0.0;
    for (std::size_t i = 0; i < 6; ++i) {
        const double d = a.top_bottom_rgb[i] - b.top_bottom_rgb[i];
        sum_sq += d * d;
    }
    return std::sqrt(sum_sq);
}

double size_mismatch(const BoundingBox& a, const BoundingBox& b) {
    const double mh = std::max(a.height, b.height);
    const double mw = std::max(a.width, b.width);
    if (mh <= 1e-6 || mw <= 1e-6) {
        return 0.0;
    }
    const double dh = std::abs(a.height - b.height) / mh;
    const double dw = std::abs(a.width - b.width) / mw;
    return 0.65 * dh + 0.35 * dw;
}

}  // namespace

FlowTracker::FlowTracker(CountingLine line, FlowTrackerConfig config)
    : line_(line), config_(config) {}

int FlowTracker::point_side(Point p) const {
    const double dx = line_.b.x - line_.a.x;
    const double dy = line_.b.y - line_.a.y;
    const double len = std::hypot(dx, dy);
    if (len <= 1e-9) {
        return 0;
    }
    const double signed_dist = ((p.y - line_.a.y) * dx - (p.x - line_.a.x) * dy) / len;
    if (signed_dist > line_.hysteresis) {
        return 1;
    }
    if (signed_dist < -line_.hysteresis) {
        return -1;
    }
    return 0;
}

std::vector<TrackedObject> FlowTracker::update(const std::vector<Detection>& detections,
                                               double dt_seconds) {
    // 1. Predict next position using smoothed velocity (damped during occlusions).
    for (auto& t : tracks_) {
        const double damp = (t.age == 0) ? 1.0 : 0.72;
        t.bbox.origin.x += t.velocity.x * damp;
        t.bbox.origin.y += t.velocity.y * damp;
        t.age += 1;
    }

    std::vector<bool> det_matched(detections.size(), false);
    std::vector<bool> trk_matched(tracks_.size(), false);

    auto apply_match = [&](std::size_t ti, std::size_t di) {
        det_matched[di] = true;
        trk_matched[ti] = true;
        auto& t = tracks_[ti];
        const Point old_c = bbox_center(t.bbox);
        const Point new_c = bbox_center(detections[di].bbox);
        const int missed = std::max(1, t.age);
        const Point inst_v{(new_c.x - old_c.x) / missed, (new_c.y - old_c.y) / missed};
        const double a = config_.velocity_ema;
        t.velocity = Point{
            a * inst_v.x + (1.0 - a) * t.velocity.x,
            a * inst_v.y + (1.0 - a) * t.velocity.y,
        };
        t.bbox = detections[di].bbox;
        t.confidence = detections[di].confidence;
        t.age = 0;
        t.hits += 1;

        if (detections[di].appearance.valid) {
            if (!t.appearance.valid) {
                t.appearance = detections[di].appearance;
            } else {
                const double ae = config_.appearance_ema;
                for (std::size_t k = 0; k < 6; ++k) {
                    t.appearance.top_bottom_rgb[k] =
                        ae * detections[di].appearance.top_bottom_rgb[k] +
                        (1.0 - ae) * t.appearance.top_bottom_rgb[k];
                }
            }
        }

        const int side = point_side(new_c);
        if (side != 0) {
            if (t.object_class == ObjectClass::person) {
                if (t.last_side == -1 && side == 1 && !t.counted_in) {
                    ++crossings_in_;
                    t.counted_in = true;
                } else if (t.last_side == 1 && side == -1 && !t.counted_out) {
                    ++crossings_out_;
                    t.counted_out = true;
                }
            }
            t.last_side = side;
        }
    };

    // Prefer active & high-hit tracks first.
    std::vector<std::size_t> order(tracks_.size());
    for (std::size_t i = 0; i < tracks_.size(); ++i) order[i] = i;
    std::sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
        if (tracks_[a].age != tracks_[b].age) return tracks_[a].age < tracks_[b].age;
        return tracks_[a].hits > tracks_[b].hits;
    });

    // 2a. Primary pass: IOU + appearance & size consistency.
    for (std::size_t ti : order) {
        double best_score = config_.iou_threshold;
        std::size_t best_di = detections.size();
        for (std::size_t di = 0; di < detections.size(); ++di) {
            if (det_matched[di] || detections[di].object_class != tracks_[ti].object_class) {
                continue;
            }
            const double iou = compute_iou(tracks_[ti].bbox, detections[di].bbox);
            if (iou < config_.iou_threshold) {
                continue;
            }
            const double app_d = appearance_distance(tracks_[ti].appearance, detections[di].appearance);
            if (app_d > config_.max_appearance_dist * 1.5) {
                continue;
            }
            const double score = iou - 0.35 * app_d - 0.15 * size_mismatch(tracks_[ti].bbox, detections[di].bbox);
            if (score > best_score || (best_di == detections.size() && iou >= config_.iou_threshold)) {
                best_score = score;
                best_di = di;
            }
        }
        if (best_di < detections.size()) {
            apply_match(ti, best_di);
        }
    }

    // 2b. Secondary pass: motion + clothing appearance Re-ID fallback for occlusions.
    for (std::size_t ti : order) {
        if (trk_matched[ti]) continue;
        const Point tc = bbox_center(tracks_[ti].bbox);
        const double diag = std::hypot(tracks_[ti].bbox.width, tracks_[ti].bbox.height);
        const double max_dist =
            std::max(0.025, diag * config_.max_center_dist_factor * (1.0 + 0.08 * tracks_[ti].age));
        double best_cost = 1e9;
        std::size_t best_di = detections.size();
        for (std::size_t di = 0; di < detections.size(); ++di) {
            if (det_matched[di] || detections[di].object_class != tracks_[ti].object_class) {
                continue;
            }
            const Point dc = bbox_center(detections[di].bbox);
            const double spatial_d = std::hypot(dc.x - tc.x, dc.y - tc.y);
            if (spatial_d > max_dist) {
                continue;
            }
            const double app_d = appearance_distance(tracks_[ti].appearance, detections[di].appearance);
            if (tracks_[ti].appearance.valid && detections[di].appearance.valid &&
                app_d > config_.max_appearance_dist) {
                continue;
            }
            const double sz_d = size_mismatch(tracks_[ti].bbox, detections[di].bbox);
            if (sz_d > 0.55) {
                continue;
            }
            const double cost = (spatial_d / max_dist) + 1.1 * app_d + 0.4 * sz_d;
            if (cost < best_cost) {
                best_cost = cost;
                best_di = di;
            }
        }
        if (best_di < detections.size()) {
            apply_match(ti, best_di);
        }
    }

    // 3. Create new tracks for unmatched detections.
    for (std::size_t di = 0; di < detections.size(); ++di) {
        if (det_matched[di]) {
            continue;
        }
        TrackState t;
        t.id = next_id_++;
        t.object_class = detections[di].object_class;
        t.confidence = detections[di].confidence;
        t.bbox = detections[di].bbox;
        t.appearance = detections[di].appearance;
        t.age = 0;
        t.hits = 1;
        t.last_side = point_side(bbox_center(t.bbox));
        tracks_.push_back(t);
    }

    // 4. Prune stale tracks.
    tracks_.erase(
        std::remove_if(tracks_.begin(), tracks_.end(),
                       [&](const TrackState& t) { return t.age > config_.max_age; }),
        tracks_.end());

    // 5. Return confirmed active tracks (keep displaying briefly through short occlusions).
    std::vector<TrackedObject> out;
    for (const auto& t : tracks_) {
        if (t.hits < config_.min_hits || t.age > config_.max_display_age) {
            continue;
        }
        std::optional<double> speed;
        if (dt_seconds > 1e-6) {
            speed = std::hypot(t.velocity.x, t.velocity.y) / dt_seconds;
        }
        out.push_back(TrackedObject{
            .track_id = "trk_" + std::to_string(t.id),
            .object_class = t.object_class,
            .confidence = t.confidence,
            .bbox = t.bbox,
            .speed_mps = speed,
        });
    }
    return out;
}

FlowStats FlowTracker::stats() const {
    std::uint64_t active = 0;
    for (const auto& t : tracks_) {
        if (t.hits >= config_.min_hits && t.age <= config_.max_display_age) {
            ++active;
        }
    }
    const double density =
        config_.zone_area_m2 > 0.0 ? (static_cast<double>(active) / config_.zone_area_m2) : 0.0;
    return FlowStats{
        .crossings_in = crossings_in_,
        .crossings_out = crossings_out_,
        .active_tracks = active,
        .density_per_m2 = density,
    };
}

}  // namespace citylens
