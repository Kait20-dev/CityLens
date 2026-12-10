add_library(citylens_interfaces INTERFACE)
target_compile_features(citylens_interfaces INTERFACE cxx_std_20)
target_include_directories(citylens_interfaces INTERFACE "${CMAKE_CURRENT_SOURCE_DIR}")

add_library(citylens_visibility STATIC
    visibility/frame_visibility_analyzer.cpp
)
target_link_libraries(citylens_visibility PUBLIC citylens_interfaces)
set_target_properties(citylens_visibility PROPERTIES CXX_EXTENSIONS OFF)

if(BUILD_TESTING)
    add_executable(engine_interfaces_test tests/interfaces.cpp)
    target_link_libraries(engine_interfaces_test PRIVATE citylens_interfaces)
    set_target_properties(engine_interfaces_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.interfaces COMMAND engine_interfaces_test)

    add_executable(engine_visibility_test tests/visibility_test.cpp)
    target_link_libraries(engine_visibility_test PRIVATE citylens_visibility)
    set_target_properties(engine_visibility_test PROPERTIES CXX_EXTENSIONS OFF)
    add_test(NAME engine.visibility COMMAND engine_visibility_test)
endif()
