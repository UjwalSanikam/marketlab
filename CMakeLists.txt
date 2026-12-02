cmake_minimum_required(VERSION 3.20)
project(MarketLab VERSION 0.2.0 LANGUAGES CXX)
option(MARKETLAB_STATIC "Statically link executables" ${WIN32})
option(MARKETLAB_SANITIZERS "Enable address and undefined behavior sanitizers" OFF)
option(MARKETLAB_BUILD_PYTHON "Build the pybind11 strategy boundary" OFF)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Export compile commands for language servers
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Optimization and warning flags
if(MSVC)
    add_compile_options(/W4 /permissive- /utf-8)
    add_compile_options("$<$<CONFIG:Release>:/O2 /Ob2 /Oi /Ot>")
else()
    add_compile_options(-Wall -Wextra -Wpedantic)
    add_compile_options("$<$<CONFIG:Release>:-O3>")
    if(MARKETLAB_STATIC)
        add_link_options(-static)
    endif()
    if(MARKETLAB_SANITIZERS)
        add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
        add_compile_options(-fno-sanitize-recover=all)
        add_link_options(-fsanitize=address,undefined)
    endif()
endif()

# Core library
execute_process(
    COMMAND git rev-parse --short HEAD
    WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
    OUTPUT_VARIABLE GIT_COMMIT_HASH
    OUTPUT_STRIP_TRAILING_WHITESPACE
    ERROR_QUIET
)
execute_process(
    COMMAND git status --porcelain
    WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
    OUTPUT_VARIABLE GIT_STATUS_OUTPUT
    OUTPUT_STRIP_TRAILING_WHITESPACE
    ERROR_QUIET
)
if(GIT_COMMIT_HASH)
    if(GIT_STATUS_OUTPUT)
        set(MARKETLAB_BUILD_REVISION "${GIT_COMMIT_HASH}-dirty")
    else()
        set(MARKETLAB_BUILD_REVISION "${GIT_COMMIT_HASH}")
    endif()
else()
    set(MARKETLAB_BUILD_REVISION "unavailable")
endif()

add_compile_definitions(MARKETLAB_BUILD_REVISION="${MARKETLAB_BUILD_REVISION}")

add_library(marketlab_core
    src/order_book.cpp
    src/reference_matcher.cpp
    src/workload_generator.cpp
    src/serializer.cpp
    src/invariants.cpp
    src/portfolio.cpp
    src/strategy.cpp
    src/simulation_engine.cpp
    src/market_data_normalizer.cpp
    src/historical_replay_engine.cpp
    src/backtest_report.cpp
    src/reference_strategy.cpp
    src/backtest_engine.cpp
    src/calibration_engine.cpp
)

target_include_directories(marketlab_core PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:include>
)
set_target_properties(marketlab_core PROPERTIES POSITION_INDEPENDENT_CODE ON)

if(MARKETLAB_BUILD_PYTHON)
    find_package(Python COMPONENTS Interpreter Development.Module REQUIRED)
    execute_process(COMMAND "${Python_EXECUTABLE}" -m pybind11 --cmakedir
        OUTPUT_VARIABLE PYBIND11_CMAKE_DIR OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
    find_package(pybind11 3 CONFIG REQUIRED PATHS "${PYBIND11_CMAKE_DIR}")
    pybind11_add_module(_native bindings/module.cpp)
    target_link_libraries(_native PRIVATE marketlab_core)
    set_target_properties(_native PROPERTIES LIBRARY_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/python/marketlab")
endif()

# CLI application
add_executable(marketlab app/main.cpp)
target_link_libraries(marketlab PRIVATE marketlab_core)

# Tests executable
enable_testing()
add_executable(marketlab_tests tests/test_matcher.cpp)
target_link_libraries(marketlab_tests PRIVATE marketlab_core)
add_test(NAME AllTests COMMAND marketlab_tests)

add_executable(marketlab_regressions tests/test_regressions.cpp)
target_link_libraries(marketlab_regressions PRIVATE marketlab_core)
target_compile_definitions(marketlab_regressions PRIVATE MARKETLAB_CLI_PATH="$<TARGET_FILE:marketlab>")
add_dependencies(marketlab_regressions marketlab)
add_test(NAME RegressionTests COMMAND marketlab_regressions)

add_executable(marketlab_sim_tests tests/test_simulation.cpp)
target_link_libraries(marketlab_sim_tests PRIVATE marketlab_core)
add_test(NAME SimTests COMMAND marketlab_sim_tests)

add_executable(marketlab_hist_tests tests/test_historical.cpp)
target_link_libraries(marketlab_hist_tests PRIVATE marketlab_core)
add_test(NAME HistTests COMMAND marketlab_hist_tests)

add_executable(marketlab_backtest_tests tests/test_backtest.cpp)
target_link_libraries(marketlab_backtest_tests PRIVATE marketlab_core)
add_test(NAME BacktestTests COMMAND marketlab_backtest_tests)

# Benchmark executable
add_executable(marketlab_benchmark benchmarks/benchmark.cpp)
target_link_libraries(marketlab_benchmark PRIVATE marketlab_core)

add_executable(marketlab_comparison benchmarks/comparison.cpp)
target_link_libraries(marketlab_comparison PRIVATE marketlab_core)
add_executable(marketlab_ladder_tests tests/test_ladder.cpp)
target_link_libraries(marketlab_ladder_tests PRIVATE marketlab_core)
add_test(NAME LadderTests COMMAND marketlab_ladder_tests)
set_tests_properties(AllTests RegressionTests SimTests HistTests BacktestTests LadderTests
    PROPERTIES WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
