#include "vision/runtime.hpp"

#include "ingestion/video_source.hpp"
#include "citylens/bytetrack_dt.hpp"

#include <opencv2/imgproc.hpp>
#include <opencv2/imgcodecs.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <set>
#include <stdexcept>
#include <syncstream>
#ifdef __linux__
#include <unistd.h>
#endif

namespace citylens::vision {
namespace {

using Clock = std::chrono::steady_clock;
using Millis = std::chrono::milliseconds;
using Time = std::chrono::sys_time<Millis>;

std::string utc(Time time) {
    using namespace std::chrono;
    const auto day = floor<days>(time);
    const year_month_day date{day};
    const hh_mm_ss clock{time - day};
    char result[32];
    std::snprintf(result, sizeof(result), "%04d-%02u-%02uT%02d:%02d:%02d.%03dZ",
                  int(date.year()), unsigned(date.month()), unsigned(date.day()),
                  int(clock.hours().count()), int(clock.minutes().count()),
                  int(clock.seconds().count()), int(clock.subseconds().count()));
    return result;
}

Json optional_number(auto value) {
    return value ? Json(*value) : Json(nullptr);
}

std::string_view status_name(VisibilityStatus status) {
    constexpr std::array values{"healthy", "degraded", "blind", "offline", "unknown"};
    return values.at(static_cast<std::size_t>(status));
}

std::string_view mode_name(InferenceMode mode) {
    constexpr std::array values{"fixed", "eco", "normal", "boost"};
    return values.at(static_cast<std::size_t>(mode));
}

Json visibility_json(std::string_view camera, Time timestamp, const VisibilityAssessment& visibility) {
    constexpr std::array names{"low_light", "overexposure", "blur", "occlusion", "frozen_frame", "signal_lost"};
    Json issues = Json::array();
    for (const auto issue : visibility.issues) {
        const auto name = names.at(static_cast<std::size_t>(issue));
        if (std::ranges::find(issues, name) == issues.end()) {
            issues.push_back(name);
        }
    }
    Json zones = Json::array();
    for (const auto& polygon : visibility.blind_zones) {
        Json points = Json::array();
        for (const auto point : polygon) {
            points.push_back({{"x", point.x}, {"y", point.y}});
        }
        zones.push_back(std::move(points));
    }
    return {{"camera_id", camera}, {"timestamp", utc(timestamp)}, {"status", status_name(visibility.status)},
            {"coverage", optional_number(visibility.coverage)}, {"issues", issues}, {"blind_zones", zones}};
}

std::optional<std::uint64_t> ram_bytes() {
#ifdef __linux__
    std::ifstream input("/proc/self/statm");
    std::uint64_t size, resident;
    const auto page = sysconf(_SC_PAGESIZE);
    if (page > 0 && input >> size >> resident) {
        return resident * static_cast<std::uint64_t>(page);
    }
#endif
    return {};
}

double cpu_percent(std::clock_t before, double wall_seconds) {
    return std::clamp(100.0 * (std::clock() - before) / CLOCKS_PER_SEC /
                      std::max(0.001, wall_seconds) / std::max(1U, std::thread::hardware_concurrency()),
                      0.0, 100.0);
}

struct Sample {
    double elapsed;
    Time timestamp;
    std::optional<double> source_time;
    SceneResult scene;
    VisibilityAssessment visibility;
    InferenceDecision decision;
};

struct Session {
    explicit Session(std::string_view id, Time origin, const CameraConfig& camera)
        : id(id), origin(origin), tracker(camera.new_track_confidence, camera.lost_seconds),
          analyzer(camera.line_deadband, camera.lost_seconds, camera.allow_unknown_visibility),
          scheduler(camera.adaptive.value_or(AdaptiveConfig{})),
          visibility(camera.source_type != "file", camera.ground_projection) {
        if (camera.tracker == "bytetrack_dt") {
            advanced_vision::TrackerConfig settings;
            settings.high_thr = camera.new_track_confidence;
            settings.new_track_thr = camera.new_track_confidence;
            settings.low_thr = std::min(0.08, settings.high_thr * 0.5);
            settings.max_lost_s = camera.lost_seconds;
            native_tracker.emplace(settings);
        }
    }

    std::string id;
    Time origin;
    MotionTracker tracker;
    std::optional<advanced_vision::ByteTrackDt> native_tracker;
    std::map<int, std::deque<TrackSample>> native_trails;
    SceneAnalyzer analyzer;
    AdaptiveScheduler scheduler;
    OpenCvVisibility visibility;
    std::vector<Track> tracks;
    std::optional<double> previous_frame_elapsed;
    InferenceMode previous_mode = InferenceMode::fixed;
    std::optional<double> last_budget_skip;
    std::optional<double> report_media_elapsed;
    std::uint64_t report_processed = 0;
    std::optional<Sample> last;
    std::optional<double> start;
    std::map<std::string, Quality> worst_quality;
    std::optional<double> last_report_elapsed;
    std::uint64_t sequence = 0;
    std::uint64_t event_id = 0;
    std::uint64_t processed = 0;
    std::uint64_t skipped = 0;
};

std::vector<Track> update_native_tracker(Session& session, const std::vector<Detection>& detections,
                                         FrameView frame, double elapsed) {
    std::vector<advanced_vision::Detection> observations;
    observations.reserve(detections.size());
    for (const auto& det : detections) {
        const auto& box = det.bbox;
        observations.push_back({static_cast<float>(box.origin.x * frame.width),
            static_cast<float>(box.origin.y * frame.height),
            static_cast<float>((box.origin.x + box.width) * frame.width),
            static_cast<float>((box.origin.y + box.height) * frame.height),
            static_cast<float>(det.confidence), static_cast<advanced_vision::ClassId>(det.object_class)});
    }
    auto matched = session.native_tracker->update(observations, elapsed);
    std::vector<Track> current;
    current.reserve(matched.size());
    std::set<int> seen;
    for (const auto& tr : matched) {
        seen.insert(tr.id);
        const auto x0 = std::clamp(static_cast<double>(tr.x0) / frame.width, 0.0, 1.0);
        const auto y0 = std::clamp(static_cast<double>(tr.y0) / frame.height, 0.0, 1.0);
        const auto x1 = std::clamp(static_cast<double>(tr.x1) / frame.width, 0.0, 1.0);
        const auto y1 = std::clamp(static_cast<double>(tr.y1) / frame.height, 0.0, 1.0);
        if (x1 <= x0 || y1 <= y0) continue;
        const BoundingBox box{{x0,y0}, x1-x0, y1-y0};
        const auto ground = ground_point(box);
        auto& history = session.native_trails[tr.id];
        if (!history.empty() && elapsed - history.back().time_sec > 0.8) history.clear();
        Point velocity{};
        if (!history.empty()) {
            const auto dt = std::max(elapsed-history.back().time_sec, 1e-6);
            velocity = {(ground.x-history.back().ground.x)/dt,
                        (ground.y-history.back().ground.y)/dt};
        }
        history.push_back({ground,elapsed});
        while (history.size() > 32) history.pop_front();
        current.push_back({{session.id + "-t" + std::to_string(tr.id),
            static_cast<ObjectClass>(tr.cls), tr.score, box, std::nullopt}, history, velocity});
    }
    std::erase_if(session.native_trails, [&](const auto& entry) {
        return !seen.contains(entry.first) && !entry.second.empty() &&
               elapsed - entry.second.back().time_sec > 3.0;
    });
    return current;
}

void wait_until(Clock::time_point deadline, std::stop_token stop) {
    std::mutex mutex;
    std::unique_lock lock(mutex);
    std::condition_variable_any timer;
    timer.wait_until(lock, stop, deadline, [] { return false; });
}

struct Counters {
    std::uint64_t frames = 0;
    std::uint64_t processed = 0;
    std::uint64_t people_detections = 0;
    std::uint64_t budget_skipped = 0;
    std::uint64_t reconnects = 0;
    std::uint64_t forward = 0;
    std::uint64_t backward = 0;
    std::uint64_t person_forward = 0;
    std::uint64_t person_backward = 0;
    std::optional<int> max_people;
    double total_latency = 0;
    std::map<std::string, double> observed_seconds;
    std::map<std::string, double> mode_seconds;
};

void send(SendQueue* sender, const std::string& path, const Json& data) {
    if (sender) {
        sender->push(path, data);
    }
}

void send_observations(Session& session, SendQueue* sender, const CameraConfig& camera,
                       std::string_view worker, std::string_view provider, double source_fps,
                       Counters& counters, std::clock_t cpu_start, double wall, bool final = false) {
    const auto& sample = *session.last;
    if (session.start && sample.elapsed > *session.start) {
        for (const auto& occupancy : sample.scene.occupancy) {
            const auto quality = session.worst_quality.at(occupancy.zone_id);
            const auto count = quality == Quality::unavailable ? Json(nullptr) : optional_number(occupancy.people);
            const auto seconds = std::llround((sample.elapsed - *session.start) * 1000) / 1000.0;
            if (quality != Quality::unavailable && occupancy.people) {
                counters.observed_seconds[occupancy.zone_id] += seconds;
            }
            send(sender, "/ingest/occupancy", {
                {"camera_id", camera.id}, {"zone_id", occupancy.zone_id}, {"worker_id", worker},
                {"session_id", session.id}, {"timestamp", utc(sample.timestamp)},
                {"source_time_ms", optional_number(sample.source_time)},
                {"observed_duration_sec", seconds},
                {"people_count", count}, {"data_quality", quality_name(quality)},
                {"coverage", optional_number(sample.visibility.coverage)},
            });
        }
        session.start = sample.elapsed;
        session.worst_quality.clear();
        // Следующее окно начинается наблюдением на общей границе.
        for (const auto& occupancy : sample.scene.occupancy) {
            session.worst_quality.emplace(occupancy.zone_id, occupancy.quality);
        }
    }

    if (session.last_report_elapsed && *session.last_report_elapsed == sample.elapsed && final) {
        return;
    }
    Json objects = Json::object();
    for (const auto& [kind, count] : sample.scene.active_objects) {
        objects[class_name(kind)] = count;
    }
    const auto interval = sample.elapsed - session.report_media_elapsed.value_or(0);
    const auto fps = interval > 0 ? Json((session.processed - session.report_processed) / interval) : Json(nullptr);
    session.report_media_elapsed = sample.elapsed;
    session.report_processed = session.processed;
    const auto mean_latency = counters.total_latency / std::max<std::uint64_t>(1, counters.processed);
    send(sender, "/ingest/telemetry", {
        {"schema_version", "1"}, {"camera_id", camera.id}, {"worker_id", worker},
        {"session_id", session.id}, {"sequence", session.sequence++}, {"timestamp", utc(sample.timestamp)},
        {"source_time_ms", optional_number(sample.source_time)},
        {"source_fps", source_fps > 0 ? Json(source_fps) : Json(nullptr)}, {"inference_fps", fps},
        {"target_inference_fps", sample.decision.target_fps}, {"processing_latency_ms", mean_latency},
        {"execution_provider", provider},
        {"dropped_frames", session.skipped}, {"processed_frames", session.processed},
        {"active_objects", objects}, {"mode", mode_name(sample.decision.mode)},
        {"cpu_percent", cpu_percent(cpu_start, wall)}, {"ram_bytes", optional_number(ram_bytes())},
        {"gpu_percent", nullptr},
        {"visibility", visibility_json(camera.id, sample.timestamp, sample.visibility)},
    });
    session.last_report_elapsed = sample.elapsed;
}

cv::Mat debug_frame(FrameView frame, const std::vector<Zone>& zones,
                 const std::vector<Track>& tracks, const Counters& counts, const SceneResult& scene,
                 std::string_view provider, const InferenceDecision& decision, const VisibilityAssessment& visibility) {
    cv::Mat source(static_cast<int>(frame.height), static_cast<int>(frame.width), CV_8UC3,
                   const_cast<std::byte*>(frame.pixels.data()), frame.row_stride);
    cv::Mat image;
    cv::cvtColor(source, image, cv::COLOR_RGB2BGR);
    const auto pixel = [&](Point p) {
        return cv::Point{static_cast<int>(p.x * (frame.width - 1)), static_cast<int>(p.y * (frame.height - 1))};
    };
    auto overlay = image.clone();
    for (const auto& polygon : visibility.blind_zones) {
        std::vector<cv::Point> points;
        std::ranges::transform(polygon, std::back_inserter(points), pixel);
        cv::fillPoly(overlay, std::vector{points}, {0, 0, 220});
    }
    cv::addWeighted(overlay, 0.32, image, 0.68, 0, image);
    for (const auto& zone : zones) {
        std::vector<cv::Point> points;
        std::ranges::transform(zone.points, std::back_inserter(points), pixel);
        cv::polylines(image, points, !zone.line, zone.line ? cv::Scalar(0, 200, 255) : cv::Scalar(255, 180, 0), 2);
    }
    for (const auto& track : tracks) {
        const auto& object = track.object;
        const auto& box = object.bbox;
        const auto p = pixel(box.origin);
        cv::rectangle(image, p, pixel({box.origin.x + box.width, box.origin.y + box.height}), {0, 230, 0}, 2);
        cv::putText(image, std::string(class_name(object.object_class)) + " #" + object.track_id +
                    " " + std::to_string(int(object.confidence * 100)) + "%", {p.x, std::max(12, p.y - 3)},
                    cv::FONT_HERSHEY_SIMPLEX, 0.45, {0, 230, 0}, 1, cv::LINE_AA);
    }
    std::string label = std::string(provider) + " " + std::string(mode_name(decision.mode)) +
                        " " + std::to_string(decision.target_fps).substr(0, 4) + " FPS " +
                        std::string(status_name(visibility.status)) +
                        "  crossings " + std::to_string(counts.person_forward) +
                        "/" + std::to_string(counts.person_backward);
    for (const auto& occupancy : scene.occupancy) {
        label += "  " + occupancy.zone_id + "=" + (occupancy.people ? std::to_string(*occupancy.people) : "?");
    }
    cv::putText(image, label, {8, 22}, cv::FONT_HERSHEY_SIMPLEX, 0.55, {255, 255, 255}, 2, cv::LINE_AA);
    return image;
}

}  // namespace

Json run_camera(const CameraConfig& camera, std::string_view worker, YoloXDetector& detector,
                SendQueue* sender, Hooks hooks, std::atomic<double>& worker_fps, std::stop_token stop, InferenceBudget* budget, std::size_t camera_index) {
    const auto started = Clock::now();
    const auto cpu_start = std::clock();
    const auto wall = [&] { return std::max(0.001, std::chrono::duration<double>(Clock::now() - started).count()); };
    const bool network = camera.source_type != "file";
    VideoSource source(camera.id, camera.uri, network, camera.recording_start);
    auto zones = camera.zones;
    std::ofstream trace;
    if (!camera.trace_output.empty()) {
        trace.open(camera.trace_output);
        if (!trace) {
            throw std::runtime_error("Cannot open tracking trace");
        }
    }
    std::optional<Session> session;
    Counters counters;
    cv::VideoWriter writer;
    cv::Size debug_size;
    double source_fps = 0;
    Clock::time_point playback_start;
    int reconnects = 0;
    auto last_fps_update = Clock::now();
    std::uint64_t last_fps_count = 0;
    const auto finish_session = [&] {
        if (session && session->last) {
            send_observations(*session, sender, camera, worker, detector.provider(), source_fps,
                              counters, cpu_start, wall(), true);
        }
    };

    for (; !stop.stop_requested();) {
        auto result = source.read();
        if (std::holds_alternative<EndOfStream>(result)) {
            break;
        }
        if (const auto* error = std::get_if<SourceError>(&result)) {
            if (network) {
                reconnects = std::min(reconnects + 1, 7);
                ++counters.reconnects;
                finish_session();
                if (reconnects == 1) {
                    const auto time = std::chrono::floor<Millis>(std::chrono::system_clock::now());
                    auto offline = visibility_json(camera.id, time,
                        {VisibilityStatus::offline, {}, {VisibilityIssue::signal_lost}, {}});
                    offline["worker_id"] = worker;
                    if (session) {
                        offline["session_id"] = session->id;
                        if (session->last && time > session->last->timestamp) {
                            const auto duration = std::min(300.0,
                                std::chrono::duration<double>(time - session->last->timestamp).count());
                            for (const auto& zone : zones) {
                                if (!zone.line) {
                                    send(sender, "/ingest/occupancy", {
                                        {"camera_id", camera.id}, {"zone_id", zone.id}, {"worker_id", worker},
                                        {"session_id", session->id}, {"timestamp", utc(time)}, {"source_time_ms", nullptr},
                                        {"observed_duration_sec", duration}, {"people_count", nullptr},
                                        {"data_quality", "unavailable"}, {"coverage", nullptr},
                                    });
                                }
                            }
                        }
                    }
                    send(sender, "/ingest/visibility", offline);
                }
                session.reset();
                std::osyncstream(std::cerr) << "Warning: " << camera.id << ": reconnecting video source\n";
                wait_until(Clock::now() + Millis{std::min(30000, 500 * (1 << (reconnects - 1)))}, stop);
                continue;
            }
            finish_session();
            throw std::runtime_error(error->message);
        }
        reconnects = 0;
        const auto frame = std::get<FrameView>(result);
        if (!session || session->id != frame.session_id) {
            finish_session();
            session.emplace(frame.session_id, frame.timestamp, camera);
            playback_start = Clock::now();
            source_fps = source.source_fps();
            session->scheduler.set_source_fps(source_fps);
            session->scheduler.set_zones(zones);
            session->visibility.set_zones(zones);
        }
        const auto elapsed = std::chrono::duration<double>(frame.timestamp - session->origin).count();
        if (camera.realtime && !network) {
            wait_until(playback_start + std::chrono::duration_cast<Clock::duration>(
                           std::chrono::duration<double>(elapsed)), stop);
            if (stop.stop_requested()) {
                break;
            }
        }
        ++counters.frames;
        auto visibility = camera.visibility_enabled() && !hooks.visibility ? session->visibility.assess(frame) :
                         VisibilityAssessment{VisibilityStatus::unknown, {}, {}, {}};
        session->scheduler.require_normal(visibility.status == VisibilityStatus::degraded);
        auto& scheduler = hooks.scheduler ? *hooks.scheduler : session->scheduler;
        auto decision = scheduler.decide(frame, camera.target_fps, hooks.scheduler || camera.adaptive.has_value());
        if (decision.target_fps <= 0) {
            decision.target_fps = camera.target_fps;
        }
        if (session->previous_frame_elapsed) {
            counters.mode_seconds[std::string(mode_name(session->previous_mode))] +=
                elapsed - *session->previous_frame_elapsed;
        }
        session->previous_frame_elapsed = elapsed;
        session->previous_mode = decision.mode;
        if (decision.run_inference && budget && !budget->admit(camera_index, decision.mode)) {
            decision.run_inference = false;
            session->scheduler.retry_pending();
            session->last_budget_skip = elapsed;
            ++counters.budget_skipped;
        }
        if (!decision.run_inference) {
            ++session->skipped;
        } else {
            if (hooks.zones) {
                if (auto changed = hooks.zones(frame)) {
                    validate_zones(*changed);
                    finish_session();
                    session->analyzer = SceneAnalyzer(camera.line_deadband, camera.lost_seconds,
                                                      camera.allow_unknown_visibility);
                    session->start.reset();
                    session->worst_quality.clear();
                    zones = std::move(*changed);
                    session->scheduler.set_zones(zones);
                    session->visibility.set_zones(zones);
                    if (camera.visibility_enabled() && !hooks.visibility) {
                        visibility = session->visibility.assess(frame);
                    }
                }
            }
            const auto inference = detector.detect(frame, zones, camera.inference_view);
            ++counters.processed;
            ++session->processed;
            counters.total_latency += inference.latency_ms;
            counters.people_detections += std::ranges::count(inference.detections, ObjectClass::person, &Detection::object_class);
            session->tracks = session->native_tracker
                ? update_native_tracker(*session, inference.detections, frame, elapsed)
                : session->tracker.update(inference.detections, elapsed);
            const auto& tracks = session->tracks;
            if (camera.adaptive && !hooks.scheduler) {
                session->scheduler.observe_tracks(tracks, zones);
            }
            if (hooks.geometry) {
                hooks.geometry(frame, tracks);
            }
            if (hooks.visibility) {
                visibility = hooks.visibility->assess(frame);
            }
            const bool overloaded = session->last_budget_skip && elapsed - *session->last_budget_skip < 1;
            if (overloaded && visibility.status == VisibilityStatus::healthy) {
                visibility.status = VisibilityStatus::degraded;
            }
            auto scene = session->analyzer.update(tracks, zones, visibility, elapsed);
            if (trace.is_open()) {
                auto tracked = Json::array();
                auto crossings = Json::array();
                auto detected = Json::array();
                for (const auto& det : inference.detections) {
                    const auto& box = det.bbox;
                    detected.push_back({{"class", class_name(det.object_class)}, {"score", det.confidence},
                        {"bbox", {box.origin.x, box.origin.y, box.width, box.height}}});
                }
                for (const auto& track : tracks) {
                    const auto& box = track.object.bbox;
                    tracked.push_back({{"id", track.object.track_id}, {"class", class_name(track.object.object_class)},
                        {"score", track.object.confidence}, {"bbox", {box.origin.x, box.origin.y, box.width, box.height}}});
                }
                for (const auto& event : scene.crossings) {
                    crossings.push_back({{"track", event.track_id}, {"zone", event.zone_id},
                        {"class", class_name(event.object_class)}, {"forward", event.forward}, {"time_s", event.time_sec}});
                }
                trace << Json{{"session", session->id}, {"time_s", elapsed}, {"tracks", tracked},
                              {"detections", detected},
                              {"crossings", crossings}, {"mode", mode_name(decision.mode)},
                              {"mode_reason", decision.reason}, {"target_inference_fps", decision.target_fps},
                              {"budget_limited", overloaded},
                              {"latency_ms", inference.latency_ms}, {"coverage_basis", "image_pedestrian_roi"},
                              {"ground_coverage", optional_number(visibility.ground_coverage)},
                              {"camera_shift", visibility.camera_shift},
                              {"visibility", visibility_json(camera.id, frame.timestamp, visibility)}}.dump() << '\n';
                if (!trace) {
                    throw std::runtime_error("Cannot write tracking trace");
                }
            }
            for (const auto& crossing : scene.crossings) {
                ++(crossing.forward ? counters.forward : counters.backward);
                if (crossing.object_class == ObjectClass::person) {
                    ++(crossing.forward ? counters.person_forward : counters.person_backward);
                }
                const auto event_time = session->origin + Millis{std::llround(crossing.time_sec * 1000)};
                const auto offset = std::chrono::duration<double, std::milli>(frame.timestamp - event_time).count();
                send(sender, "/ingest/events", {
                    {"event_id", camera.id + ":" + session->id + ":" + std::to_string(++session->event_id)},
                    {"camera_id", camera.id}, {"zone_id", crossing.zone_id}, {"worker_id", worker},
                    {"session_id", session->id}, {"timestamp", utc(event_time)},
                    {"source_time_ms", frame.source_time_ms ? Json(std::max(0.0, *frame.source_time_ms - offset)) : Json(nullptr)},
                    {"type", "line_crossing"}, {"track_id", crossing.track_id},
                    {"object_class", class_name(crossing.object_class)}, {"direction", crossing.forward ? "forward" : "backward"},
                    {"confidence", crossing.confidence}, {"data_quality", quality_name(crossing.quality)},
                });
            }
            if (!session->start || (session->last && elapsed - session->last->elapsed > std::max(2.0, 3 / camera.target_fps))) {
                session->start = elapsed;
                session->worst_quality.clear();
            }
            for (const auto& occupancy : scene.occupancy) {
                auto& quality = session->worst_quality[occupancy.zone_id];
                quality = std::max(quality, occupancy.quality);
                if (occupancy.people) {
                    counters.max_people = std::max(counters.max_people.value_or(0), *occupancy.people);
                }
            }
            const auto clock = Clock::now();
            const auto delta = std::chrono::duration<double>(clock - last_fps_update).count();
            if (delta >= 1.0) {
                worker_fps.store((counters.processed - last_fps_count) / delta);
                last_fps_update = clock;
                last_fps_count = counters.processed;
            }
            session->last = Sample{elapsed, frame.timestamp, frame.source_time_ms, std::move(scene), visibility, decision};
            if (!session->last_report_elapsed || elapsed - *session->last_report_elapsed >= camera.report_seconds) {
                send_observations(*session, sender, camera, worker, detector.provider(), source_fps,
                                  counters, cpu_start, wall());
            }
        }
        if (session->last && !camera.debug_output.empty()) {
            const cv::Size size{static_cast<int>(frame.width), static_cast<int>(frame.height)};
            if (!writer.isOpened()) {
                debug_size = size;
                if (!writer.open(camera.debug_output, cv::VideoWriter::fourcc('m', 'p', '4', 'v'),
                                 source_fps > 0 ? source_fps : camera.target_fps, size)) {
                    throw std::runtime_error("Cannot open debug MP4 output");
                }
            }
            if (size != debug_size) {
                throw std::runtime_error("Video dimensions changed while writing debug output");
            }
            writer.write(debug_frame(frame, zones, session->tracks, counters, session->last->scene,
                        detector.provider(), decision, hooks.visibility ? session->last->visibility : visibility));
        }
        if (!camera.preview_output.empty() && decision.run_inference && session->last) {
            const auto temp = camera.preview_output + ".tmp.jpg";
            if (!cv::imwrite(temp, debug_frame(frame, zones, session->tracks, counters,
                            session->last->scene, detector.provider(), decision, session->last->visibility))) {
                throw std::runtime_error("Cannot encode native preview");
            }
            std::filesystem::rename(temp, camera.preview_output);
        }

        if (camera.max_frames && counters.frames >= camera.max_frames) {
            break;
        }
    }
    const auto seconds = wall();
    worker_fps.store(counters.processed / seconds);
    finish_session();
    if (counters.processed == 0 && !stop.stop_requested()) {
        throw std::runtime_error("No video frames processed");
    }
    return {{"camera_id", camera.id}, {"provider", detector.provider()}, {"frames_read", counters.frames},
        {"decoder_dropped_frames", source.dropped_frames()},
        {"processed_frames", counters.processed}, {"skipped_frames", counters.frames - counters.processed},
        {"mode_seconds", counters.mode_seconds}, {"budget_skipped_frames", counters.budget_skipped},
        {"source_reconnect_attempts", counters.reconnects}, {"people_detections", counters.people_detections},
        {"max_people_in_zone", optional_number(counters.max_people)}, {"forward_crossings", counters.forward},
        {"backward_crossings", counters.backward}, {"person_forward_crossings", counters.person_forward},
        {"person_backward_crossings", counters.person_backward},
        {"source_fps", source_fps > 0 ? Json(source_fps) : Json(nullptr)},
        {"inference_fps", counters.processed / seconds}, {"wall_seconds", seconds},
        {"observed_seconds_by_zone", counters.observed_seconds},
        {"mean_inference_ms", counters.total_latency / std::max<std::uint64_t>(1, counters.processed)},
        {"cpu_percent", cpu_percent(cpu_start, seconds)}, {"ram_bytes", optional_number(ram_bytes())},
        {"gpu_percent", nullptr}};
}

}  // namespace citylens::vision
