// detect_frame MODEL FRAME.rgb WIDTH HEIGHT INPUT TILE OVERLAP FULL_PASS CONF NMS_IOU
// Reads a raw RGB8 frame, runs the tiled plan and prints "x0,y0,x1,y1,score,class" lines.
// Used by tools/compare_cpp.py to check parity with the Python harness.
#include "citylens/vision_adapter.hpp"

#include <chrono>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

int main(int argc, char** argv) {
    if (argc != 11 && (argc != 12 || std::string(argv[11]) != "cuda")) {
        std::cerr << "usage: detect_frame MODEL FRAME.rgb W H INPUT TILE OVERLAP FULL_PASS CONF NMS_IOU [cuda]\n";
        return 2;
    }
    try {
        const int W = std::stoi(argv[3]), H = std::stoi(argv[4]), input = std::stoi(argv[5]), tile = std::stoi(argv[6]);
        std::ifstream f(argv[2], std::ios::binary);
        std::vector<std::uint8_t> rgb(static_cast<std::size_t>(W) * H * 3);
        if (!f.read(reinterpret_cast<char*>(rgb.data()), static_cast<std::streamsize>(rgb.size()))) {
            std::cerr << "short read: expected " << rgb.size() << " bytes\n";
            return 1;
        }
        using namespace citylens::advanced_vision;
        TilePlan plan;
        plan.mode = tile > 0 ? TilePlan::Mode::tiles : TilePlan::Mode::full;
        if (tile > 0) plan.bands = {TileBand{0.f, 1.f, tile, std::stof(argv[7])}};
        plan.full_frame_pass = std::stoi(argv[8]) != 0;
        YoloxDetector det(argv[1], input, input, 2, argc == 12);
        const ImageView frame{rgb.data(), W, H, static_cast<std::size_t>(W) * 3};
        const auto windows = plan_windows(W, H, plan);
        const auto t0 = std::chrono::steady_clock::now();
        const auto dets = run_plan(det, frame, windows, plan, std::stof(argv[9]), std::stof(argv[10]));
        const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        std::fprintf(stderr, "windows=%zu detections=%zu run_plan_ms=%.1f\n", windows.size(), dets.size(), ms);
        for (const auto& d : dets)
            std::printf("%.3f,%.3f,%.3f,%.3f,%.5f,%d\n", d.x0, d.y0, d.x1, d.y1, d.score, static_cast<int>(d.cls));
    } catch (const std::exception& e) {
        std::cerr << "error: " << e.what() << "\n";
        return 1;
    }
    return 0;
}
