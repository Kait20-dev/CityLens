#include "visibility/opencv_visibility.hpp"

#include <algorithm>
#include <cmath>

namespace citylens::vision {
namespace {
constexpr int grid_x = 12;
constexpr int grid_y = 8;
constexpr int cell_size = 24;
const cv::Size image_size{grid_x * cell_size, grid_y * cell_size};

double ground_area(const GroundProjection& matrix, int x, int y) {
    std::array<Point, 4> corners{{
        {double(x) / image_size.width, double(y) / image_size.height},
        {double(x + 1) / image_size.width, double(y) / image_size.height},
        {double(x + 1) / image_size.width, double(y + 1) / image_size.height},
        {double(x) / image_size.width, double(y + 1) / image_size.height},
    }};
    for (auto& p : corners) {
        const auto w = matrix[6] * p.x + matrix[7] * p.y + matrix[8];
        if (std::abs(w) < 1e-8) {
            return 0;
        }
        p = {(matrix[0] * p.x + matrix[1] * p.y + matrix[2]) / w,
             (matrix[3] * p.x + matrix[4] * p.y + matrix[5]) / w};
    }
    double twice = 0;
    for (std::size_t i = 0; i < corners.size(); ++i) {
        const auto a = corners[i], b = corners[(i + 1) % corners.size()];
        twice += a.x * b.y - a.y * b.x;
    }
    return std::abs(twice) * 0.5;
}
}

OpenCvVisibility::OpenCvVisibility(bool live, std::optional<GroundProjection> projection)
    : live_(live), projection_(projection), roi_(image_size, CV_8U, cv::Scalar(0)),
      bad_(grid_y, grid_x, CV_32F, cv::Scalar(0)) {
    cv::createHanningWindow(window_, image_size, CV_32F);
}

void OpenCvVisibility::set_zones(const std::vector<Zone>& zones) {
    roi_ = observation_roi(zones, image_size, false);
    last_sample_.reset();
}

VisibilityAssessment OpenCvVisibility::assess(std::optional<FrameView> frame) {
    using Status = VisibilityStatus;
    using Issue = VisibilityIssue;
    if (!frame) {
        problem_.release();
        reference_.release();
        reference_gray_.release();
        previous_.release();
        last_sample_.reset();
        bad_.setTo(0);
        repeat_seconds_ = moving_seconds_ = pending_seconds_ = 0;
        status_ = pending_ = Status::unknown;
        return latest_ = {Status::offline, {}, {Issue::signal_lost}, {}};
    }
    const auto now = std::chrono::duration<double>(frame->timestamp.time_since_epoch()).count();
    if (last_sample_ && now - *last_sample_ < 0.18) {
        return latest_;
    }
    const auto elapsed = last_sample_ ? std::min(now - *last_sample_, 0.5) : 0.2;
    last_sample_ = now;
    const auto gray = observation_image(*frame, image_size);
    cv::Mat edges, laplace;
    cv::Laplacian(gray, laplace, CV_32F);
    cv::Canny(gray, edges, 35, 90);
    if (!previous_.empty()) {
        // Only a demonstrably changing live feed can be declared frozen.
        if (cv::norm(gray, previous_, cv::NORM_INF) == 0) {
            repeat_seconds_ += elapsed;
        } else {
            repeat_seconds_ = 0;
            moving_seconds_ += elapsed;
        }
    }
    previous_ = gray;
    const bool frozen = live_ && moving_seconds_ >= 1 && repeat_seconds_ >= 4;

    double response = 0;
    cv::Point2d shift{};
    cv::Mat edge_float;
    edges.convertTo(edge_float, CV_32F);
    if (!reference_.empty()) {
        cv::Mat weighted_reference, weighted_current;
        cv::multiply(reference_, window_, weighted_reference);
        cv::multiply(edge_float, window_, weighted_current);
        shift = cv::phaseCorrelate(weighted_reference, weighted_current, cv::noArray(), &response);
    }
    const bool moved = response > 0.29 && std::hypot(shift.x, shift.y) > 8;
    if (reference_.empty() && cv::countNonZero(edges) > 0.025 * edges.total()) {
        reference_ = edge_float;
        reference_gray_ = gray.clone();
    }

    std::array<bool, 6> issues{};
    cv::Mat problem(image_size, CV_8U, cv::Scalar(0));
    const auto mark = [&](Issue value) { issues[static_cast<std::size_t>(value)] = true; };
    for (int y = 0; y < grid_y; ++y) {
        for (int x = 0; x < grid_x; ++x) {
            const cv::Rect cell{x * cell_size, y * cell_size, cell_size, cell_size};
            const auto pixels = gray(cell);
            const auto roi_cell = roi_(cell);
            const auto roi_pixels = cv::countNonZero(roi_cell);
            if (cv::countNonZero(roi_) && roi_pixels == 0) continue;
            const auto local_mask = roi_pixels ? roi_cell : cv::Mat{};
            const auto sample_count = roi_pixels ? roi_pixels : cell.area();
            const auto count = [&](const cv::Mat& selected) {
                cv::Mat relevant;
                if (local_mask.empty()) return cv::countNonZero(selected);
                cv::bitwise_and(selected,local_mask,relevant);
                return cv::countNonZero(relevant);
            };
            cv::Scalar mean, contrast, lap_mean, lap_std;
            cv::meanStdDev(pixels, mean, contrast, local_mask);
            cv::meanStdDev(laplace(cell), lap_mean, lap_std, local_mask);
            const auto low = static_cast<double>(count(pixels < 25)) / sample_count;
            const auto high = static_cast<double>(count(pixels > 245)) / sample_count;
            const auto edge_fraction = static_cast<double>(count(edges(cell))) / sample_count;
            const bool dark = low > 0.82 && contrast[0] < 14 && edge_fraction < 0.025;
            const bool glare = high > 0.62 && edge_fraction < 0.06;
            const auto background_edges = reference_.empty() ? 0.0 :
                double(count(reference_(cell) > 0)) / sample_count;
            const bool previously_textured = background_edges > 0.025;
            const bool occluded = previously_textured && contrast[0] < 8 &&
                edge_fraction < std::min(0.018, background_edges * 0.3);
            double reference_variance = 0;
            if (!reference_gray_.empty()) {
                cv::Mat reference_laplace;
                cv::Laplacian(reference_gray_(cell), reference_laplace, CV_32F);
                cv::Scalar average, deviation;
                cv::meanStdDev(reference_laplace, average, deviation, local_mask);
                reference_variance = deviation[0] * deviation[0];
            }
            const bool blurred = previously_textured && reference_variance > 48 &&
                lap_std[0] * lap_std[0] < reference_variance * 0.20 &&
                edge_fraction < background_edges * 0.5;
            auto& score = bad_.at<float>(y, x);
            const bool bad = dark || glare || occluded || blurred;
            score += static_cast<float>((bad - score) * (1 - std::exp(-elapsed / (bad ? 0.33 : 0.75))));
            if (score < 0.58 && !frozen && !moved) {
                continue;
            }
            problem(cell).setTo(255);
            if (dark) mark(Issue::low_light);
            if (glare) mark(Issue::overexposure);
            if (occluded) mark(Issue::occlusion);
            if (blurred && !occluded) mark(Issue::blur);
        }
    }
    if (frozen) mark(Issue::frozen_frame);


    const auto roi_count = cv::countNonZero(roi_);
    cv::Mat lost;
    cv::bitwise_and(roi_, problem, lost);
    const auto lost_count = cv::countNonZero(lost);
    const auto unusable = roi_count ? double(lost_count) / roi_count :
        double(cv::countNonZero(problem)) / problem.total();
    const auto desired = frozen || moved || unusable >= (status_ == Status::blind ? 0.83 : 0.94) ? Status::blind :
        unusable >= (status_ == Status::degraded ? 0.025 : 0.06) ? Status::degraded : Status::healthy;
    if (desired != pending_) {
        pending_ = desired;
        pending_seconds_ = 0;
    }
    pending_seconds_ += elapsed;
    if (pending_seconds_ >= (status_ == Status::unknown ? 0.4 : desired > status_ ? 0.5 : 1.0)) {
        status_ = desired;
    }

    VisibilityAssessment result{status_, {}, {}, {}};
    if (roi_count && status_ != Status::unknown && !moved) {
        result.coverage = 1 - unusable;
        if (projection_) {
            double total = 0, visible = 0;
            for (int y = 0; y < roi_.rows; ++y) {
                for (int x = 0; x < roi_.cols; ++x) {
                    if (roi_.at<std::uint8_t>(y, x)) {
                        const auto area = ground_area(*projection_, x, y);
                        total += area;
                        if (!lost.at<std::uint8_t>(y, x)) {
                            visible += area;
                        }
                    }
                }
            }
            if (total > 0 && std::isfinite(total)) {
                result.ground_coverage = visible / total;
            }
        }
    }
    result.camera_shift = moved;
    for (std::size_t i = 0; i < issues.size(); ++i) {
        if (issues[i]) result.issues.push_back(static_cast<Issue>(i));
    }
    std::vector<std::vector<cv::Point>> contours;
    cv::findContours(problem, contours, cv::RETR_EXTERNAL, cv::CHAIN_APPROX_SIMPLE);
    for (const auto& contour : contours) {
        std::vector<cv::Point> outline;
        cv::approxPolyDP(contour, outline, 1, true);
        if (outline.size() < 3) {
            continue;
        }
        auto& polygon = result.blind_zones.emplace_back();
        for (const auto point : outline) {
            polygon.push_back({double(point.x) / (image_size.width - 1), double(point.y) / (image_size.height - 1)});
        }
    }
    problem_ = problem.clone();
    return latest_ = std::move(result);
}

}  // namespace citylens::vision
