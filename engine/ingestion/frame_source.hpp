#pragma once

#include "common/frame.hpp"

#include <string>
#include <variant>

namespace citylens {

struct EndOfStream {};
struct SourceError {
    std::string message;
};

class FrameSource {
public:
    virtual ~FrameSource() = default;
    // Память кадра действительна до следующего read() или уничтожения источника.
    virtual std::variant<FrameView, EndOfStream, SourceError> read() = 0;
};

}  // namespace citylens
