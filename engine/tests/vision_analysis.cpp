#include "vision/analysis.hpp"

#include <cmath>
#include <iostream>
#include <stdexcept>

using namespace citylens;
using namespace citylens::vision;

namespace {

void require(bool condition, const char* message) {
    if (!condition) {
        throw std::runtime_error(message);
    }
}

Track person(std::string id, double x, double y = 0.6) {
    return {{std::move(id), ObjectClass::person, 0.9, {{x - 0.05, y - 0.2}, 0.1, 0.2}, {}}, {}, {}};
}

void tracker() {
    MotionTracker first(0.5, 0.8);
    MotionTracker second(0.5, 0.8);
    Detection detection{ObjectClass::person, 0.8, {{0.2, 0.2}, 0.15, 0.3}};
    const auto initial = first.update({detection}, 0);
    require(initial.size() == 1, "Expected a new track");
    require(second.update({detection}, 0)[0].object.track_id == initial[0].object.track_id,
            "Track counters must be per camera");
    require(first.update({}, 0.26).empty(), "Predicted tracks must not count as visible");
    detection.bbox.origin.x += 0.03;
    detection.confidence = 0.35;
    auto recovered = first.update({detection}, 0.51);
    require(recovered.size() == 1 && recovered[0].object.track_id == initial[0].object.track_id,
            "Short dropout should preserve the track");
    require(recovered[0].trajectory.size() == 2, "Track should retain its positions");
    require(first.update({detection}, 1.5).empty(), "Low confidence must not create new tracks");
    detection.confidence = 0.8;
    const auto fresh = first.update({detection, {ObjectClass::car, 0.9, detection.bbox}}, 1.6);
    require(fresh.size() == 2 && fresh[0].object.track_id != fresh[1].object.track_id &&
            fresh[0].object.track_id != initial[0].object.track_id, "Expected new distinct ids");
}

void analysis() {
    const std::vector<Zone> zones{
        {"roi", false, {{0.1, 0.2}, {0.9, 0.2}, {0.9, 0.9}, {0.1, 0.9}}},
        {"line", true, {{0.5, 0.2}, {0.5, 0.8}}}
    };
    validate_zones(zones);
    SceneAnalyzer analyzer(0.02, 0.8, false);
    const VisibilityAssessment healthy{VisibilityStatus::healthy, 1, {}, {}};
    require(analyzer.update({}, zones, healthy, 0).occupancy[0].people == 0, "Visible empty frame is zero");
    auto holed_zones = zones;
    holed_zones[0].mask = std::make_shared<GroundMask>(GroundMask{3, 3, {1,1,1,1,0,1,1,1,1}});
    validate_zones(holed_zones);
    SceneAnalyzer mask_analyzer(0.02, 0.8, false);
    const auto masked_result = mask_analyzer.update({person("hole", 0.5, 0.5), person("path", 0.85, 0.5)},
                                                    holed_zones, healthy, 0);
    require(masked_result.occupancy[0].people == 1, "Occupancy must exclude a hole in the measured mask");
    auto result = analyzer.update({person("a", 0.3), person("b", 0.7), person("c", 0.95)}, zones, healthy, 0.1);
    require(result.occupancy[0].people == 2, "Occupancy uses feet and counts only inside the ROI");
    require(analyzer.update({person("a", 0.49)}, zones, healthy, 0.2).crossings.empty(), "Line deadband left");
    require(analyzer.update({person("a", 0.51)}, zones, healthy, 0.3).crossings.empty(), "Line deadband right");
    result = analyzer.update({person("a", 0.7)}, zones, healthy, 0.4);
    require(result.crossings.size() == 1 && !result.crossings[0].forward, "Expected backward crossing");
    require(std::abs(result.crossings[0].time_sec - 0.25) < 1e-8, "Interpolate crossing time");
    result = analyzer.update({person("a", 0.3)}, zones, healthy, 0.5);
    require(result.crossings.size() == 1 && result.crossings[0].forward, "Expected return crossing");
    analyzer.update({person("outside", 0.3, 0.9)}, zones, healthy, 0.6);
    require(analyzer.update({person("outside", 0.7, 0.9)}, zones, healthy, 0.7).crossings.empty(),
            "Motion beyond the endpoints must not count");
    const VisibilityAssessment masked{VisibilityStatus::degraded, 0.8, {VisibilityIssue::occlusion},
        {{{0.45, 0.4}, {0.55, 0.4}, {0.55, 0.7}, {0.45, 0.7}}}};
    result = analyzer.update({person("a", 0.7)}, zones, masked, 0.8);
    require(!result.occupancy[0].people && result.crossings.empty(), "Masked ROI and line are unavailable");
    result = analyzer.update({person("a", 0.7)}, zones, healthy, 0.9);
    require(result.crossings.empty(), "Do not bridge masked frames");
    const VisibilityAssessment unknown{VisibilityStatus::unknown, {}, {}, {}};
    require(!analyzer.update({}, zones, unknown, 1).occupancy[0].people, "Unknown must not be interpreted as zero");
    SceneAnalyzer demo(0.02, 0.8, true);
    result = demo.update({}, zones, unknown, 1);
    require(result.occupancy[0].people == 0 && result.occupancy[0].quality == Quality::degraded,
            "Explicit demo override must remain degraded");
}

}  // namespace

int main() {
    try {
        tracker();
        analysis();
        std::cout << "tracking, occlusion, counting and independent camera state passed\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
