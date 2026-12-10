#include "visibility/opencv_visibility.hpp"
#include "vision/runtime.hpp"
#include <opencv2/imgcodecs.hpp>
#include <fstream>
#include <iostream>

using namespace citylens;
using namespace citylens::vision;

int main(int argc, char** argv) {
    if (argc != 3) { std::cerr << "Usage: citylens_visibility MANIFEST OUTPUT\n"; return 2; }
    try {
        cv::setNumThreads(1);
        std::ifstream input(argv[1]);
        const auto plan = Json::parse(input);
        std::ofstream output(argv[2]);
        for (const auto& test : plan) {
            const auto zones = load_zones(test.at("zones"));
            OpenCvVisibility analyzer(false);
            analyzer.set_zones(zones);
            VisibilityAssessment assessment{};
            cv::Mat last;
            int index=0;
            for (const auto& path : test.at("frames")) {
                auto image = cv::imread(path.get<std::string>());
                if (image.empty()) throw std::runtime_error("Cannot read diagnostic frame");
                cv::cvtColor(image,last,cv::COLOR_BGR2RGB);
                const auto millis = index++ * 250;
                const FrameView frame{{reinterpret_cast<const std::byte*>(last.data),last.step[0]*last.rows},
                    static_cast<unsigned>(last.cols),static_cast<unsigned>(last.rows),last.step[0],
                    std::chrono::sys_time<std::chrono::milliseconds>{std::chrono::milliseconds{millis}},{}};
                assessment=analyzer.assess(frame);
            }
            if (last.empty() || analyzer.problem_mask().empty()) throw std::runtime_error("No diagnostic frames");
            auto roi=observation_roi(zones,last.size(),false);
            cv::Mat bad;
            cv::resize(analyzer.problem_mask(),bad,last.size(),0,0,cv::INTER_NEAREST);
            cv::bitwise_and(bad,roi,bad);
            const auto total=cv::countNonZero(roi), lost=cv::countNonZero(bad);
            auto overlay=last.clone();
            overlay.setTo(cv::Scalar{100,100,100},roi);
            if (assessment.status!=VisibilityStatus::unknown) {
                cv::Mat good;
                cv::bitwise_and(~bad,roi,good);
                overlay.setTo(cv::Scalar{0,210,0},good);
                cv::Mat uncertain;
                cv::dilate(bad,uncertain,cv::getStructuringElement(cv::MORPH_RECT,{15,15}));
                cv::bitwise_and(uncertain,roi,uncertain);
                overlay.setTo(cv::Scalar{255,210,0},uncertain);
                overlay.setTo(cv::Scalar{255,0,0},bad);
            }
            cv::addWeighted(last,.6,overlay,.4,0,overlay);
            cv::cvtColor(overlay,overlay,cv::COLOR_RGB2BGR);
            const std::string name=test.at("name");
            cv::Mat outline;
            cv::Canny(roi,outline,20,60);
            overlay.setTo(cv::Scalar{255,180,0},outline);
            const auto label=name+" pixels="+std::to_string(total)+" visible="+std::to_string(total?1.0-double(lost)/total:0);
            cv::putText(overlay,label,{8,22},cv::FONT_HERSHEY_SIMPLEX,.5,{255,255,255},1);
            const auto path=test.at("output").get<std::string>();
            cv::imwrite(path,overlay);
            cv::imwrite(path+".mask.png",bad);
            Json issues=Json::array();
            constexpr std::array names{"low_light","overexposure","blur","occlusion","frozen_frame","signal_lost"};
            for (const auto issue:assessment.issues) issues.push_back(names.at(static_cast<int>(issue)));
            constexpr std::array statuses{"healthy","degraded","blind","offline","unknown"};
            Json result={{"name",name},{"status",statuses.at(static_cast<int>(assessment.status))},
                {"mask_pixels",total},{"problem_pixels",lost},{"visible_image_fraction",total?Json(1.0-double(lost)/total):Json(nullptr)},
                {"problem_image_fraction",total?Json(double(lost)/total):Json(nullptr)},
                {"issues",issues},{"camera_shift",assessment.camera_shift},{"visible_ground_area_m2",nullptr},
                {"problem_ground_area_m2",nullptr},{"ground_fraction",nullptr}};
            result["problem_polygons"] = Json::array();
            for (const auto& polygon : assessment.blind_zones) {
                Json points = Json::array();
                for (const auto point : polygon) points.push_back({{"x",point.x},{"y",point.y}});
                result["problem_polygons"].push_back(points);
            }
            if (test.contains("truth")) {
                const auto truth=cv::imread(test["truth"].get<std::string>(),cv::IMREAD_GRAYSCALE);
                cv::Mat expected;
                cv::bitwise_and(truth,roi,expected);
                cv::Mat intersection,united;
                cv::bitwise_and(bad,expected,intersection);
                cv::bitwise_or(bad,expected,united);
                const auto overlap=cv::countNonZero(intersection);
                const auto count=cv::countNonZero(united);
                result["iou"]=count?Json(double(overlap)/count):Json(nullptr);
                const auto actual=cv::countNonZero(expected);
                result["mask_recall"]=actual?Json(double(overlap)/actual):Json(nullptr);
            }
            output<<result.dump()<<'\n';
            output.flush();
        }
    } catch (const std::exception& e) {std::cerr<<e.what()<<'\n';return 1;}
}
