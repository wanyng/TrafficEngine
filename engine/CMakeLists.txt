# engine/CMakeLists.txt
#
# 目标服务器正式构建。开发机若无 cmake, 可直接用 ./build.sh。
#
#   cmake -S . -B build [-DUSE_LIBPCAP=ON]
#   cmake --build build -j
#
# 产物: build/traffic-engine
cmake_minimum_required(VERSION 3.10)
project(traffic_engine LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
set(CMAKE_CXX_FLAGS_RELEASE "-O2")
add_compile_options(-Wall -Wextra -Wno-unused-parameter)

option(USE_LIBPCAP "启用 libpcap 实时抓包 (需 libpcap-dev)" OFF)
option(USE_AFPACKET "启用 AF_PACKET FANOUT 多线程收包 (Linux, 需 root/CAP_NET_RAW)" OFF)
option(USE_LIGHTGBM "启用 LightGBM 模型后端 (M2)" OFF)

# 核心源 (不含 legacy)
set(SOURCES
  src/engine_config.cpp
  src/packet_parser.cpp
  src/flow_manager.cpp
  src/feature_contract.cpp
  src/label_schema.cpp
  src/rule_engine.cpp
  src/model_backend_stub.cpp
  src/result_writer.cpp
  src/capture_file_pcap.cpp
  src/capture_libpcap.cpp
  src/capture_afpacket.cpp
  src/capture_afpacket_v3.cpp
  src/capture_dpdk_stub.cpp
  src/capture_factory.cpp
  src/main.cpp
)

add_executable(traffic-engine ${SOURCES})
target_include_directories(traffic-engine PRIVATE include)

if(USE_LIBPCAP)
  message(STATUS "启用 libpcap 实时抓包")
  target_compile_definitions(traffic-engine PRIVATE HAVE_LIBPCAP)
  target_link_libraries(traffic-engine pcap)
endif()

if(USE_AFPACKET)
  message(STATUS "启用 AF_PACKET FANOUT 多线程收包")
  target_compile_definitions(traffic-engine PRIVATE HAVE_AFPACKET)
endif()

if(USE_LIGHTGBM)
  message(STATUS "启用 LightGBM 模型后端 (需 M2 实现 + lib_lightgbm.so)")
  target_compile_definitions(traffic-engine PRIVATE HAVE_LIGHTGBM)
  # M2 将在此 target_link_libraries(traffic-engine _lightgbm) 并指定头/库路径
endif()

install(TARGETS traffic-engine RUNTIME DESTINATION bin)
