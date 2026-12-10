#pragma once

#include "ingestion/frame_source.hpp"

#include <opencv2/videoio.hpp>

namespace citylens::vision {

class VideoSource final : public FrameSource {
public:
    VideoSource(std::string camera, std::string uri, bool network,
                std::optional<std::chrono::sys_time<std::chrono::milliseconds>> recording_start);
    std::variant<FrameView, EndOfStream, SourceError> read() override;
    double source_fps() const;

private:
    bool open();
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
    std::chrono::steady_clock::time_point steady_origin_;
};

}  // namespace citylens::vision
