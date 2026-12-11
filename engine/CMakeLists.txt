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
