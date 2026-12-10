#include "scheduler/adaptive_scheduler.hpp"
#include "scheduler/inference_budget.hpp"
#include "visibility/opencv_visibility.hpp"

#include <stdexcept>

using namespace citylens;
using namespace citylens::vision;
using namespace std::chrono_literals;

namespace {
void require(bool condition, const char* message) {
    if (!condition) {
        throw std::runtime_error(message);
    }
}

FrameView view(const cv::Mat& image, int time_ms) {
    return {{reinterpret_cast<const std::byte*>(image.data), image.step[0] * image.rows},
            static_cast<std::uint32_t>(image.cols), static_cast<std::uint32_t>(image.rows),
            image.step[0], std::chrono::sys_time<std::chrono::milliseconds>{1ms * time_ms}, {}};
}
}

int main() {
    cv::setNumThreads(1);
    const std::vector<Zone> zones{
        {"roi", false, {{0, 0}, {1, 0}, {1, 1}, {0, 1}}},
        {"gate", true, {{0.5, 0.1}, {0.5, 0.9}}},
    };
    cv::Mat still(192, 288, CV_8UC3);
    cv::RNG rng(501);
    rng.fill(still, cv::RNG::UNIFORM, 55, 180);
    cv::Mat common_texture;
    cv::GaussianBlur(still, common_texture, {3, 3}, 0.7);
    AdaptiveScheduler scheduler({});
    scheduler.set_source_fps(12);
    scheduler.set_zones(zones);
    require(scheduler.decide(view(still, 0), 10, true).mode == InferenceMode::normal, "start normal");
    InferenceDecision idle{};
    int empty_runs = 0;
    for (int t = 100; t < 4800; t += 100) {
        idle = scheduler.decide(view(still, t), 10, true);
        if (t >= 3000 && idle.run_inference) ++empty_runs;
    }
    require(idle.mode == InferenceMode::eco && idle.target_fps == 2, "static scene in eco");
    require(empty_runs >= 3 && empty_runs <= 5, "periodic detection in eco");
    cv::Mat moving = still.clone();
    moving(cv::Rect{40, 100, 25, 30}).setTo(245);
    auto decision = scheduler.decide(view(moving, 4800), 10, true);
    require(decision.mode == InferenceMode::normal && decision.run_inference, "immediate wakeup on motion");
    Track track{};
    track.object.object_class = ObjectClass::person;
    track.object.bbox = {{0.47, 0.45}, 0.05, 0.15};
    scheduler.observe_tracks({track}, zones);
    decision = scheduler.decide(view(moving, 4900), 10, true);
    require(decision.mode == InferenceMode::boost && decision.target_fps == 12, "near-line boost source cap");

    OpenCvVisibility visibility(true, GroundProjection{1, 0, 0, 0, 1, 0, 0, 0, 1});
    visibility.set_zones(zones);
    VisibilityAssessment assessment{};
    for (int t = 0; t <= 6000; t += 200) {
        assessment = visibility.assess(view(common_texture, t));
    }
    require(assessment.status == VisibilityStatus::healthy && assessment.coverage == 1 &&
            assessment.ground_coverage == 1, "unchanging live scene stays healthy");
    auto covered = common_texture.clone();
    covered(cv::Rect{48, 48, 96, 96}).setTo(255);
    for (int t = 6200; t <= 7600; t += 200) {
        assessment = visibility.assess(view(covered, t));
    }
    require(assessment.status == VisibilityStatus::degraded && assessment.coverage &&
            *assessment.coverage < 1 && *assessment.coverage > 0 && !assessment.blind_zones.empty(),
            "localized glare produces mask and partial coverage");
    const cv::Mat no_image = cv::Mat::zeros(still.size(), still.type());
    for (int t = 7800; t <= 9500; t += 200) {
        assessment = visibility.assess(view(no_image, t));
    }
    require(assessment.status == VisibilityStatus::blind && assessment.coverage == 0, "lens covered");
    assessment = visibility.assess({});
    require(assessment.status == VisibilityStatus::offline && !assessment.coverage, "signal lost");

    require(visibility.problem_mask().empty(), "offline clears diagnostic mask");
    // A narrow ROI must be evaluated using its own pixels, not surrounding texture.
    OpenCvVisibility narrow(false);
    narrow.set_zones({{"narrow", false, {{0.01,0}, {0.05,0}, {0.05,1}, {0.01,1}}}});
    for (int t = 0; t <= 1600; t += 200) narrow.assess(view(common_texture, t));
    auto locally_dark = common_texture.clone();
    locally_dark(cv::Rect{0,0,18,locally_dark.rows}).setTo(0);
    for (int t = 1800; t <= 4200; t += 200) assessment = narrow.assess(view(locally_dark, t));
    require(assessment.status == VisibilityStatus::blind && assessment.coverage == 0,
            "thin ROI sees local darkness despite surrounding texture");

    OpenCvVisibility shifted(false);
    shifted.set_zones(zones);
    shifted.assess(view(common_texture, 0));
    cv::Mat moved;
    const cv::Mat transform = (cv::Mat_<double>(2, 3) << 1, 0, 18, 0, 1, 13);
    cv::warpAffine(common_texture, moved, transform, still.size());
    for (int t = 200; t <= 1600; t += 200) assessment = shifted.assess(view(moved, t));
    require(assessment.camera_shift && assessment.status == VisibilityStatus::blind, "repositioned camera");

    OpenCvVisibility frozen(true);
    frozen.set_zones(zones);
    for (int t = 0; t <= 1600; t += 200) {
        auto changed = common_texture.clone();
        changed(cv::Rect{24 + t / 200, 100, 20, 20}).setTo(180);
        frozen.assess(view(changed, t));
    }
    for (int t = 1800; t <= 7000; t += 200) assessment = frozen.assess(view(common_texture, t));
    require(assessment.status == VisibilityStatus::blind &&
            std::ranges::find(assessment.issues, VisibilityIssue::frozen_frame) != assessment.issues.end(),
            "exact repetitions after live activity");

    InferenceBudget budget(8, 2, 2);
    const auto now = InferenceBudget::Clock::now();
    require(budget.admit(0, InferenceMode::normal, now), "first camera reserve");
    require(budget.admit(1, InferenceMode::eco, now), "second camera reserve");
    require(!budget.admit(0, InferenceMode::normal, now + 300ms), "surplus reserved for boost");
    require(budget.admit(0, InferenceMode::boost, now + 300ms), "priority grant");
    require(budget.admit(1, InferenceMode::eco, now + 500ms), "no starvation");
}
