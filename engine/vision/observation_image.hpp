#pragma once

#include "vision/analysis.hpp"

#include <opencv2/imgproc.hpp>

namespace citylens::vision {

inline cv::Mat observation_image(FrameView frame, cv::Size size) {
    cv::Mat rgb(frame.height, frame.width, CV_8UC3,
                const_cast<std::byte*>(frame.pixels.data()), frame.row_stride);
    cv::Mat small, gray;
    cv::resize(rgb, small, size, 0, 0, cv::INTER_AREA);
    cv::cvtColor(small, gray, cv::COLOR_RGB2GRAY);
    return gray;
}

inline cv::Mat observation_roi(const std::vector<Zone>& zones, cv::Size size, bool fallback) {
    cv::Mat mask(size, CV_8U, cv::Scalar(0));
    bool configured = false;
    for (const auto& zone : zones) {
        if (zone.line) {
            continue;
        }
        configured = true;
        cv::Mat area(size, CV_8U, cv::Scalar(0));
        if (zone.mask) {
            cv::Mat source(zone.mask->height, zone.mask->width, CV_8U,
                           const_cast<std::uint8_t*>(zone.mask->pixels.data()));
            cv::resize(source, area, size, 0, 0, cv::INTER_NEAREST);
        } else {
            std::vector<cv::Point> points;
            for (const auto point : zone.points) {
                points.emplace_back(cvRound(point.x * (size.width - 1)), cvRound(point.y * (size.height - 1)));
            }
            cv::fillPoly(area, std::vector{points}, cv::Scalar(255));
        }
        cv::bitwise_or(mask, area, mask);
    }
    if (!configured && fallback) {
        mask.setTo(255);
    }
    return mask;
}

}  // namespace citylens::vision
