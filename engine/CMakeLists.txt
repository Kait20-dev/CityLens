add_library(citylens_interfaces INTERFACE)
target_compile_features(citylens_interfaces INTERFACE cxx_std_20)
target_include_directories(citylens_interfaces INTERFACE "${CMAKE_CURRENT_SOURCE_DIR}")

add_library(citylens_visibility STATIC
    visibility/frame_visibility_analyzer.cpp
)
target_link_libraries(citylens_visibility PUBLIC citylens_interfaces)
set_target_properties(citylens_visibility PROPERTIES CXX_EXTENSIONS OFF)

add_library(citylens_vision STATIC
    vision/flow_tracker.cpp
    vision/crosswalk_detector.cpp
)
target_link_libraries(citylens_vision PUBLIC citylens_interfaces)
set_target_properties(citylens_vision PROPERTIES CXX_EXTENSIONS OFF)

if(BUILD_TESTING)
    add_executable(engine_interfaces_test tests/interfaces.cpp)
    target_link_libraries(engine_interfaces_test PRIVATE citylens_interfaces)
    set_target_properties(engine_interfaces_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.interfaces COMMAND engine_interfaces_test)

    add_executable(engine_visibility_test tests/visibility_test.cpp)
    target_link_libraries(engine_visibility_test PRIVATE citylens_visibility)
    set_target_properties(engine_visibility_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.visibility COMMAND engine_visibility_test)

    add_executable(engine_flow_tracker_test tests/flow_tracker_test.cpp)
    target_link_libraries(engine_flow_tracker_test PRIVATE citylens_vision)
    set_target_properties(engine_flow_tracker_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.flow_tracker COMMAND engine_flow_tracker_test)

    add_executable(engine_crosswalk_test tests/crosswalk_test.cpp)
    target_link_libraries(engine_crosswalk_test PRIVATE citylens_vision)
    set_target_properties(engine_crosswalk_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.crosswalk COMMAND engine_crosswalk_test)
endif()

add_library(citylens_vision_analysis STATIC vision/analysis.cpp)
target_link_libraries(citylens_vision_analysis PUBLIC citylens_interfaces)
set_target_properties(citylens_vision_analysis PROPERTIES CXX_EXTENSIONS OFF)

if(BUILD_TESTING)
    add_executable(engine_vision_test tests/vision_analysis.cpp)
    target_link_libraries(engine_vision_test PRIVATE citylens_vision_analysis)
    set_target_properties(engine_vision_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.vision_analysis COMMAND engine_vision_test)
endif()

option(CITYLENS_BUILD_VISION "Build the OpenCV and ONNX Runtime Vision Engine" OFF)
if(CITYLENS_BUILD_VISION)
    find_package(OpenCV 4 REQUIRED COMPONENTS core imgproc imgcodecs videoio)
    find_package(Threads REQUIRED)
    find_package(PkgConfig REQUIRED)
    pkg_check_modules(CITYLENS_CURL REQUIRED IMPORTED_TARGET libcurl>=7.85)
    find_package(nlohmann_json 3.10 REQUIRED)

    set(ONNXRUNTIME_ROOT "" CACHE PATH "ONNX Runtime SDK directory")
    find_path(ONNXRUNTIME_INCLUDE_DIR onnxruntime_cxx_api.h
        HINTS "${ONNXRUNTIME_ROOT}" PATH_SUFFIXES include include/onnxruntime REQUIRED)
    find_library(ONNXRUNTIME_LIBRARY onnxruntime
        HINTS "${ONNXRUNTIME_ROOT}" PATH_SUFFIXES lib lib64 REQUIRED)
    add_library(citylens_onnxruntime UNKNOWN IMPORTED)
    set_target_properties(citylens_onnxruntime PROPERTIES
        IMPORTED_LOCATION "${ONNXRUNTIME_LIBRARY}"
        INTERFACE_INCLUDE_DIRECTORIES "${ONNXRUNTIME_INCLUDE_DIR}")

    add_library(citylens_native_vision STATIC
        ../research/advanced_vision/cpp/src/vision_adapter.cpp
        ../research/advanced_vision/cpp/src/bytetrack_dt.cpp)
    target_include_directories(citylens_native_vision PUBLIC
        "${CMAKE_CURRENT_SOURCE_DIR}/../research/advanced_vision/cpp/include")
    target_compile_features(citylens_native_vision PUBLIC cxx_std_20)
    target_link_libraries(citylens_native_vision PUBLIC citylens_onnxruntime PRIVATE nlohmann_json::nlohmann_json)
    set_target_properties(citylens_native_vision PROPERTIES CXX_EXTENSIONS OFF)

    add_library(citylens_vision_runtime STATIC
        ingestion/video_source.cpp
        scheduler/adaptive_scheduler.cpp
        visibility/opencv_visibility.cpp
        vision/backend_client.cpp
        vision/config.cpp
        vision/detector.cpp
        vision/runtime.cpp)
    target_link_libraries(citylens_vision_runtime
        PUBLIC citylens_vision_analysis citylens_onnxruntime citylens_native_vision nlohmann_json::nlohmann_json
        PRIVATE ${OpenCV_LIBS} PkgConfig::CITYLENS_CURL Threads::Threads)
    set_target_properties(citylens_vision_runtime PROPERTIES CXX_EXTENSIONS OFF)
    add_executable(citylens_visibility visibility/diagnose.cpp)
    target_link_libraries(citylens_visibility PRIVATE citylens_vision_runtime ${OpenCV_LIBS})
    add_executable(citylens_vision vision/main.cpp)
    target_link_libraries(citylens_vision PRIVATE citylens_vision_runtime opencv_core Threads::Threads)
    set_target_properties(citylens_vision PROPERTIES CXX_EXTENSIONS OFF)
    if(BUILD_TESTING)
        add_executable(engine_intelligent_test tests/intelligent_processing.cpp)
        target_link_libraries(engine_intelligent_test PRIVATE citylens_vision_runtime ${OpenCV_LIBS})
        set_target_properties(engine_intelligent_test PROPERTIES CXX_EXTENSIONS OFF)
        add_test(NAME engine.intelligent_processing COMMAND engine_intelligent_test)
    endif()
endif()
