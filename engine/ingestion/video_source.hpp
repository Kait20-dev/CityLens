#pragma once

#include "ingestion/frame_source.hpp"

#include <opencv2/videoio.hpp>
#include <condition_variable>
#include <mutex>
#include <thread>

namespace citylens::vision {

class VideoSource final : public FrameSource {
public:
    VideoSource(std::string camera, std::string uri, bool network,
                std::optional<std::chrono::sys_time<std::chrono::milliseconds>> recording_start);
    std::variant<FrameView, EndOfStream, SourceError> read() override;
    double source_fps() const;
    std::uint64_t dropped_frames() const;

private:
    bool open();
    void decode_live(std::stop_token stop);
    struct LiveFrame {
        cv::Mat rgb;
        double pts_ms;
        std::uint64_t id;
        std::string session;
        std::chrono::sys_time<std::chrono::milliseconds> timestamp;
    };
    std::string camera_;
    std::string uri_;
    bool network_;
    std::optional<std::chrono::sys_time<std::chrono::milliseconds>> recording_start_;
    std::string session_;
    cv::VideoCapture capture_;
    cv::Mat bgr_;
    cv::Mat rgb_;
    std::uint64_t frame_id_ = 0;
    double last_source_ms_ = -1;
    std::chrono::sys_time<std::chrono::milliseconds> origin_;
    mutable std::mutex live_mutex_;
    std::condition_variable_any live_ready_;
    std::optional<LiveFrame> latest_;
    std::optional<LiveFrame> current_;
    bool disconnected_ = false;
    double live_fps_ = 0;
    std::uint64_t dropped_ = 0;
    std::jthread decoder_;
};

}  // namespace citylens::vision
