# zeroday — ReXGlue recompiled project for 0 Day Attack on Earth.
#
# The SDK package provides rexglue_project and the rexglue_setup_* functions.

cmake_minimum_required(VERSION 3.25)
project(zeroday LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if (REXSDK_DIR)
  add_subdirectory("${REXSDK_DIR}" rexglue-sdk)
else ()
  find_package(rexglue 0.11.0 REQUIRED CONFIG)
endif ()
rexglue_project(zeroday OUTPUT_DIR generated/default)

# Host sources. src/main.cpp stays on the executable.
set(ZERODAY_HOST_SOURCES
  src/zeroday_hooks.cpp
  src/script_pad.cpp
  src/fps_counter.cpp
  src/frame_dump.cpp
)

# OBJECT and never STATIC, an archive drops the REX_EXPORT symbols.
add_library(zeroday_common OBJECT ${ZERODAY_HOST_SOURCES})
rexglue_setup_host_library(zeroday_common)
# frame_dump.cpp writes PNGs with SDL_SavePNG.
target_link_libraries(zeroday_common PRIVATE SDL3::SDL3-shared)

if (WIN32)
  add_executable(zeroday WIN32 src/main.cpp)
else ()
  add_executable(zeroday src/main.cpp)
endif ()

rexglue_setup_target(zeroday)

target_link_libraries(zeroday PRIVATE zeroday_common)
