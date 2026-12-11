// track_sequence DETS.csv  — reads "t,x0,y0,x1,y1,score,cls" rows (grouped by t, ascending),
// runs ByteTrackDt and prints "t,id,cls,x0,y0,x1,y1" for every confirmed track of every frame.
#include "citylens/bytetrack_dt.hpp"

#include <cstdio>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

int main(int argc, char** argv) {
    using namespace citylens::advanced_vision;
    if (argc != 2) {
        std::cerr << "usage: track_sequence DETS.csv\n";
        return 2;
    }
    std::ifstream in(argv[1]);
    std::string line;
    ByteTrackDt tracker;
    std::vector<Detection> frame;
    double cur_t = -1;
    bool have = false;
    auto flush = [&]() {
        for (const auto& o : tracker.update(frame, cur_t))
            std::printf("%.6f,%d,%d,%.3f,%.3f,%.3f,%.3f\n", cur_t, o.id, static_cast<int>(o.cls), o.x0, o.y0, o.x1, o.y1);
        frame.clear();
    };
    try {
        while (std::getline(in, line)) {
            if (line.empty()) continue;
            std::stringstream ss(line);
            std::string f;
            std::vector<double> v;
            while (std::getline(ss, f, ',')) v.push_back(f.empty() ? -1 : std::stod(f));
            if (v.size() != 7) throw std::runtime_error("bad row: " + line);
            if (have && v[0] != cur_t) flush();
            cur_t = v[0];
            have = true;
            if (v[5] >= 0)  // score < 0 marks an empty frame
                frame.push_back({static_cast<float>(v[1]), static_cast<float>(v[2]), static_cast<float>(v[3]),
                                 static_cast<float>(v[4]), static_cast<float>(v[5]), static_cast<ClassId>(static_cast<int>(v[6]))});
        }
        if (have) flush();
    } catch (const std::exception& e) {
        std::cerr << "error: " << e.what() << "\n";
        return 1;
    }
    return 0;
}
