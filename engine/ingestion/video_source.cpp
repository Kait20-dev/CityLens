#include "ingestion/video_source.hpp"

#include <opencv2/imgproc.hpp>

#include <cmath>
#include <iomanip>
#include <random>
#include <sstream>
#include <stdexcept>

namespace citylens::vision {

VideoSource::VideoSource(std::string camera, std::string uri, bool network,
                         std::optional<std::chrono::sys_time<std::chrono::milliseconds>> recording_start)
    : camera_(std::move(camera)), uri_(std::move(uri)), network_(network), recording_start_(recording_start) {
    if (!network_ && !open()) {
        throw std::runtime_error("Cannot open local video");
    }
}

bool VideoSource::open() {
    bool opened;
    if (network_) {
        opened = capture_.open(uri_, cv::CAP_FFMPEG,
                               {cv::CAP_PROP_OPEN_TIMEOUT_MSEC, 3000, cv::CAP_PROP_READ_TIMEOUT_MSEC, 3000});
    } else {
        opened = capture_.open(uri_, cv::CAP_ANY);
    }
    if (!opened) {
        return false;
    }
    std::random_device random;
    std::ostringstream session;
    for (int i = 0; i < 4; ++i) {
        session << std::hex << std::setfill('0') << std::setw(8) << static_cast<std::uint32_t>(random());
    }
    session_ = session.str();
    frame_id_ = 0;
    last_source_ms_ = -1;
    origin_ = recording_start_.value_or(std::chrono::floor<std::chrono::milliseconds>(std::chrono::system_clock::now()));
    steady_origin_ = std::chrono::steady_clock::now();
    return true;
}

double VideoSource::source_fps() const {
    const double fps = capture_.get(cv::CAP_PROP_FPS);
    return fps > 0 && std::isfinite(fps) ? fps : 0;
}

std::variant<FrameView, EndOfStream, SourceError> VideoSource::read() {
    if (!capture_.isOpened() && !open()) {
        return SourceError{"Cannot connect to video source"};
    }
    if (!capture_.read(bgr_) || bgr_.empty()) {
        if (network_) {
            capture_.release();
            return SourceError{"Video source disconnected"};
        }
        const double total = capture_.get(cv::CAP_PROP_FRAME_COUNT);
        if (total > 0 && frame_id_ + 1 < total) {
            return SourceError{"Local video decoding stopped before expected end"};
        }
        return EndOfStream{};
    }
    if (bgr_.type() != CV_8UC3) {
        return SourceError{"Video decoder did not return BGR8"};
    }
    cv::cvtColor(bgr_, rgb_, cv::COLOR_BGR2RGB);

    double ms;
    std::optional<double> source_ms;
    if (network_) {
        ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - steady_origin_).count();
    } else {
        ms = capture_.get(cv::CAP_PROP_POS_MSEC);
        if (!std::isfinite(ms) || ms < 0 || ms <= last_source_ms_) {
            if (const auto fps = source_fps(); fps > 0) {
                ms = std::max(last_source_ms_ + 1000 / fps, frame_id_ * 1000 / fps);
            } else {
                return SourceError{"Missing video timestamps and FPS"};
            }
        }
        last_source_ms_ = ms;
        source_ms = ms;
    }

    return FrameView{
        {reinterpret_cast<const std::byte*>(rgb_.data), rgb_.step * static_cast<std::size_t>(rgb_.rows)},
        static_cast<std::uint32_t>(rgb_.cols), static_cast<std::uint32_t>(rgb_.rows), rgb_.step,
        origin_ + std::chrono::milliseconds{static_cast<std::int64_t>(std::llround(ms))},
        source_ms, camera_, session_, frame_id_++,
    };
}

}  // namespace citylens::vision
