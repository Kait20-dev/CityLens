#include "ingestion/frame_source.hpp"
#include "scheduler/inference_scheduler.hpp"
#include "visibility/visibility_analyzer.hpp"
#include "vision/tracker.hpp"

#include <type_traits>

static_assert(std::is_abstract_v<citylens::FrameSource>);
static_assert(std::is_abstract_v<citylens::Tracker>);
static_assert(std::is_abstract_v<citylens::VisibilityAnalyzer>);
static_assert(std::is_abstract_v<citylens::InferenceScheduler>);

int main() {}
