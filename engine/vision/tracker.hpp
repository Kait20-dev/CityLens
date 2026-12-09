#pragma once

#include "common/frame.hpp"

#include <string>
#include <vector>

namespace citylens {

enum class ObjectClass { person, car, bus, truck, bicycle, motorcycle, other };

struct BoundingBox {
    Point origin;
    double width;
    double height;
};

struct TrackedObject {
    std::string track_id;
    ObjectClass object_class;
    double confidence;
    BoundingBox bbox;
    std::optional<double> speed_mps;
};

// Экземпляр обрабатывает кадры одной сессии одной камеры.
class Tracker {
public:
    virtual ~Tracker() = default;
    virtual std::vector<TrackedObject> track(FrameView frame) = 0;
};

}  // namespace citylens
