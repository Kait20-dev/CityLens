#include "vision/runtime.hpp"

#include <algorithm>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <memory>
#include <syncstream>

#include <opencv2/core.hpp>

namespace {

volatile std::sig_atomic_t interrupted = 0;

void on_signal(int) {
    interrupted = 1;
}

}  // namespace

int main(int argc, char** argv) {
    using namespace citylens::vision;
    if (argc != 2) {
        std::cerr << "Usage: citylens_vision CONFIG.json\n";
        return 2;
    }
    try {
        auto config = load_config(argv[1]);
        if (const auto* url = std::getenv("CITYLENS_BACKEND_URL")) {
            config.worker.backend_url = url;
        }
        // Избегаем конкуренции отдельных thread pool OpenCV и ONNX Runtime.
        cv::setNumThreads(1);
        YoloXDetector detector(config.detector);
        std::cerr << "ONNX Runtime execution provider: " << detector.provider() << '\n';
        std::signal(SIGINT, on_signal);
        std::signal(SIGTERM, on_signal);

        std::unique_ptr<BackendClient> backend;
        std::unique_ptr<SendQueue> sender;
        std::vector<std::atomic<double>> fps(config.cameras.size());
        std::vector<std::atomic<bool>> completed(config.cameras.size());
        const auto worker_payload = [&](bool final = false) {
            double total = 0;
            for (std::size_t i = 0; i < fps.size(); ++i) {
                if (final || !completed[i].load()) {
                    total += fps[i].load();
                }
            }
            return Json{{"worker_id", config.worker.id}, {"execution_provider", detector.provider()},
                        {"inference_fps", total > 0 ? Json(total) : Json(nullptr)}}.dump();
        };
        std::jthread heartbeat;
        const auto beat_path = "/workers/" + url_segment(config.worker.id) + "/heartbeat";
        if (!config.worker.backend_url.empty()) {
            const auto* token = std::getenv("CITYLENS_SERVICE_TOKEN");
            backend = std::make_unique<BackendClient>(config.worker.backend_url, token ? token : "");
            backend->post("/workers", worker_payload());
            for (auto& camera : config.cameras) {
                const auto remote = backend->get("/engine/cameras/" + url_segment(camera.id) + "/config");
                if (remote.at("camera").at("enabled") != true ||
                    remote.at("camera").at("worker_id") != config.worker.id) {
                    throw std::runtime_error("Camera " + camera.id + " is disabled or assigned to another worker");
                }
                if (camera.inherit_adaptive && remote.at("camera").value("adaptive_fps", false)) {
                    camera.adaptive.emplace();
                }
                auto configured = load_zones(remote.at("zones"));
                if (camera.zones.empty()) {
                    camera.zones = std::move(configured);
                    continue;
                }
                for (const auto& zone : camera.zones) {
                    if (std::ranges::none_of(configured, [&](const auto& item) {
                        return zone.id == item.id && zone.line == item.line;
                    })) {
                        throw std::runtime_error("Camera " + camera.id + " has an unconfigured zone: " + zone.id);
                    }
                }
            }
            sender = std::make_unique<SendQueue>(*backend, config.worker.queue_capacity);
            heartbeat = std::jthread([&](std::stop_token stop) {
                std::condition_variable_any timer;
                std::mutex mutex;
                std::unique_lock lock(mutex);
                while (!stop.stop_requested()) {
                    timer.wait_for(lock, stop, std::chrono::seconds(config.worker.heartbeat_seconds),
                                   [] { return false; });
                    if (!stop.stop_requested()) {
                        try {
                            backend->post(beat_path, worker_payload());
                        } catch (const std::exception& error) {
                            std::osyncstream(std::cerr) << "Warning: heartbeat: " << error.what() << '\n';
                        }
                    }
                }
            });
        }

        std::unique_ptr<InferenceBudget> budget;
        if (config.worker.budget_fps) {
            budget = std::make_unique<InferenceBudget>(*config.worker.budget_fps,
                                                       config.worker.reserved_fps, config.cameras.size());
        }
        std::stop_source stop;
        std::atomic<std::size_t> finished = 0;
        std::atomic<bool> failed = false;
        std::vector<std::jthread> cameras;
        for (std::size_t i = 0; i < config.cameras.size(); ++i) {
            cameras.emplace_back([&, i](std::stop_token thread_stop) {
                std::stop_callback forward_stop(thread_stop, [&] { stop.request_stop(); });
                try {
                    const auto result = run_camera(config.cameras[i], config.worker.id, detector, sender.get(),
                                                   {}, fps[i], stop.get_token(), budget.get(), i);
                    std::osyncstream(std::cout) << result.dump() << '\n';
                } catch (const std::exception& error) {
                    failed = true;
                    std::osyncstream(std::cerr) << "Camera " << config.cameras[i].id << ": " << error.what() << '\n';
                }
                completed[i] = true;
                ++finished;
            });
        }
        auto report_queue = std::chrono::steady_clock::now();
        const bool queue_diagnostics = sender && std::getenv("CITYLENS_QUEUE_DIAGNOSTICS");
        const auto queue_line = [&] {
            std::osyncstream(std::cerr) << "citylens_queue " << sender->metrics().dump() << '\n';
        };
        while (finished.load() < cameras.size()) {
            if (queue_diagnostics && std::chrono::steady_clock::now() >= report_queue) {
                queue_line();
                report_queue = std::chrono::steady_clock::now() + std::chrono::seconds(1);
            }
            if (interrupted) {
                stop.request_stop();
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(25));
        }
        for (auto& camera : cameras) {
            camera.join();
        }
        if (backend) {
            sender->finish();
            if (queue_diagnostics) {
                queue_line();
            }
            heartbeat.request_stop();
            heartbeat.join();
            backend->post(beat_path, worker_payload(true));
        }
        return failed ? 1 : 0;
    } catch (const std::exception& error) {
        std::cerr << "Vision Engine: " << error.what() << '\n';
        return 1;
    }
}
