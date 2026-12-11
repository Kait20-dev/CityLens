cmake_minimum_required(VERSION 3.20)
project(citylens_vision_adapter CXX)

# Standalone on purpose: engine/ is not modified by this research branch.
# The engine team can add this directory with add_subdirectory() once ONNX Runtime
# becomes an agreed engine dependency (docs/DECISIONS.md lists it as planned).
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(ONNXRUNTIME_ROOT "" CACHE PATH "Unpacked onnxruntime-linux-x64-<ver> release (include/, lib/)")
find_path(ORT_INCLUDE onnxruntime_cxx_api.h HINTS ${ONNXRUNTIME_ROOT}/include REQUIRED)
find_library(ORT_LIB onnxruntime HINTS ${ONNXRUNTIME_ROOT}/lib REQUIRED)
find_package(nlohmann_json 3.10 REQUIRED)

add_library(citylens_vision_adapter src/vision_adapter.cpp)
target_include_directories(citylens_vision_adapter PUBLIC include ${ORT_INCLUDE})
target_link_libraries(citylens_vision_adapter PUBLIC ${ORT_LIB} PRIVATE nlohmann_json::nlohmann_json)
target_compile_options(citylens_vision_adapter PRIVATE -Wall -Wextra -Wpedantic -Wconversion -Wno-sign-conversion)

add_executable(detect_frame tools/detect_frame.cpp)
target_link_libraries(detect_frame PRIVATE citylens_vision_adapter)
set_target_properties(detect_frame PROPERTIES BUILD_RPATH ${ONNXRUNTIME_ROOT}/lib)

add_library(citylens_bytetrack src/bytetrack_dt.cpp)
target_include_directories(citylens_bytetrack PUBLIC include ${ORT_INCLUDE})
target_link_libraries(citylens_bytetrack PUBLIC ${ORT_LIB})
target_compile_options(citylens_bytetrack PRIVATE -Wall -Wextra -Wpedantic -Wconversion -Wno-sign-conversion)

add_executable(track_sequence tools/track_sequence.cpp)
target_link_libraries(track_sequence PRIVATE citylens_bytetrack)
