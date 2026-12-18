cmake_minimum_required(VERSION 3.20)

set(REDIS_PVXS_IOC_VERSION_FILE "${CMAKE_CURRENT_SOURCE_DIR}/VERSION")
if(NOT EXISTS "${REDIS_PVXS_IOC_VERSION_FILE}")
  message(FATAL_ERROR "Missing VERSION file: ${REDIS_PVXS_IOC_VERSION_FILE}")
endif()
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${REDIS_PVXS_IOC_VERSION_FILE}")

file(READ "${REDIS_PVXS_IOC_VERSION_FILE}" REDIS_PVXS_IOC_VERSION)
string(STRIP "${REDIS_PVXS_IOC_VERSION}" REDIS_PVXS_IOC_VERSION)
include(cmake/ProjectVersion.cmake)

project(redis-pvxs-ioc VERSION "${REDIS_PVXS_IOC_VERSION_CORE}" LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(REDIS_PVXS_IOC_BUILD_TESTS "Build redis-pvxs-ioc unit tests" ON)
option(REDIS_PVXS_IOC_ENABLE_GRPC "Build reflected PVA RPC to gRPC forwarding" ON)
option(REDIS_PVXS_IOC_ENABLE_CHANNELFINDER "Build the one-shot ChannelFinder publication tool" ON)

set(EPICS_BASE "${CMAKE_SOURCE_DIR}/third_party/epics-base" CACHE PATH "Path to built epics-base")
set(PVXS_ROOT "${CMAKE_SOURCE_DIR}/third_party/pvxs" CACHE PATH "Path to built pvxs")

find_package(Perl REQUIRED)
if(REDIS_PVXS_IOC_ENABLE_CHANNELFINDER)
  find_package(CURL REQUIRED)
endif()

# ---- gRPC + protobuf for the RPC->gRPC forwarding feature ------------------
# Provided by the dev packages installed in the Dockerfile
# (libgrpc++-dev libprotobuf-dev protobuf-compiler protobuf-compiler-grpc) or a
# source build. Protobuf in MODULE mode (Ubuntu ships no ProtobufConfig.cmake;
# CMake's FindProtobuf provides Protobuf_PROTOC_EXECUTABLE + protobuf::libprotobuf).
# gRPC ships gRPCConfig.cmake (gRPC::grpc++ + gRPC::grpc_cpp_plugin).
if(REDIS_PVXS_IOC_ENABLE_GRPC)
  find_package(Protobuf REQUIRED)
  find_package(gRPC CONFIG REQUIRED)
endif()

set(
  REDIS_PVXS_IOC_GIT_REVISION_OVERRIDE
  ""
  CACHE STRING
  "Explicit git revision to embed in version metadata"
)

if(REDIS_PVXS_IOC_GIT_REVISION_OVERRIDE)
  set(REDIS_PVXS_IOC_GIT_REVISION "${REDIS_PVXS_IOC_GIT_REVISION_OVERRIDE}")
elseif(DEFINED ENV{REDIS_PVXS_IOC_GIT_REVISION} AND NOT "$ENV{REDIS_PVXS_IOC_GIT_REVISION}" STREQUAL "")
  set(REDIS_PVXS_IOC_GIT_REVISION "$ENV{REDIS_PVXS_IOC_GIT_REVISION}")
else()
  set(REDIS_PVXS_IOC_GIT_REVISION "unknown")
  find_package(Git QUIET)
  if(GIT_FOUND AND EXISTS "${CMAKE_SOURCE_DIR}/.git")
    execute_process(
      COMMAND ${GIT_EXECUTABLE} rev-parse --short=12 HEAD
      RESULT_VARIABLE REDIS_PVXS_IOC_GIT_REVISION_RESULT
      WORKING_DIRECTORY ${CMAKE_SOURCE_DIR}
      OUTPUT_VARIABLE REDIS_PVXS_IOC_GIT_REVISION_CANDIDATE
      OUTPUT_STRIP_TRAILING_WHITESPACE
      ERROR_QUIET
    )
    if(REDIS_PVXS_IOC_GIT_REVISION_RESULT EQUAL 0
        AND NOT REDIS_PVXS_IOC_GIT_REVISION_CANDIDATE STREQUAL "")
      set(REDIS_PVXS_IOC_GIT_REVISION "${REDIS_PVXS_IOC_GIT_REVISION_CANDIDATE}")
    endif()
  endif()
endif()

set(REDIS_PVXS_IOC_GENERATED_INCLUDE_DIR
  "${CMAKE_BINARY_DIR}/generated/include/redis_pvxs_ioc")
file(MAKE_DIRECTORY "${REDIS_PVXS_IOC_GENERATED_INCLUDE_DIR}")

configure_file(
  "${CMAKE_SOURCE_DIR}/include/redis_pvxs_ioc/version.h.in"
  "${REDIS_PVXS_IOC_GENERATED_INCLUDE_DIR}/version.h"
  @ONLY
)

if(NOT DEFINED EPICS_HOST_ARCH OR EPICS_HOST_ARCH STREQUAL "")
  execute_process(
    COMMAND ${PERL_EXECUTABLE} ${EPICS_BASE}/lib/perl/EpicsHostArch.pl
    OUTPUT_VARIABLE EPICS_HOST_ARCH
    OUTPUT_STRIP_TRAILING_WHITESPACE
  )
endif()

message(STATUS "redis-pvxs-ioc VERSION=${PROJECT_VERSION}")
message(STATUS "EPICS_BASE=${EPICS_BASE}")
message(STATUS "PVXS_ROOT=${PVXS_ROOT}")
message(STATUS "EPICS_HOST_ARCH=${EPICS_HOST_ARCH}")

set(EPICS_BASE_LIB "${EPICS_BASE}/lib/${EPICS_HOST_ARCH}")
set(PVXS_LIB "${PVXS_ROOT}/lib/${EPICS_HOST_ARCH}")
set(PVXS_USR "${PVXS_ROOT}/bundle/usr/${EPICS_HOST_ARCH}")
set(SHARED_LIB_EXT "${CMAKE_SHARED_LIBRARY_SUFFIX}")
set(PVXS_BUNDLE_EVENT_LIB "${PVXS_USR}/lib/libevent${SHARED_LIB_EXT}")

if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  set(EPICS_COMPILER_DIR "compiler/clang")
else()
  set(EPICS_COMPILER_DIR "compiler/gcc")
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
  set(EPICS_OS_DIR "os/Darwin")
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  set(EPICS_OS_DIR "os/Linux")
else()
  message(FATAL_ERROR "Unsupported platform ${CMAKE_SYSTEM_NAME}")
endif()

foreach(_required
    "${EPICS_BASE_LIB}/libCom${SHARED_LIB_EXT}"
    "${PVXS_LIB}/libpvxs${SHARED_LIB_EXT}")
  if(NOT EXISTS "${_required}")
    message(FATAL_ERROR
      "Missing built dependency: ${_required}\n"
      "Build epics-base and pvxs first. See docs/building-from-source.md for the dependency bootstrap steps.")
  endif()
endforeach()

set(PVXS_EXTRA_INCLUDE_DIRS)
set(PVXS_EXTRA_LINK_LIBS)
if(EXISTS "${PVXS_BUNDLE_EVENT_LIB}")
  list(APPEND PVXS_EXTRA_INCLUDE_DIRS "${PVXS_USR}/include")
  # PVXS already links event_core and event_pthreads. Linking monolithic
  # libevent as well creates two copies of its global threading state on macOS
  # and can deadlock server construction. Follow PVXS's transitive dependencies.
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux")
  message(FATAL_ERROR
    "Missing bundled libevent: ${PVXS_BUNDLE_EVENT_LIB}\n"
    "Build pvxs/bundle libevent before configuring this project.")
endif()

set(YAML_BUILD_SHARED_LIBS OFF CACHE BOOL "Build yaml-cpp as a static library" FORCE)
add_subdirectory(third_party/yaml-cpp)
add_subdirectory(third_party/redis-adapter)

# ---- Generated gRPC server-reflection stubs --------------------------------
# The IOC compiles in only the standard gRPC reflection proto; it discovers any
# backend service's schema at runtime, so it carries no application proto.
if(REDIS_PVXS_IOC_ENABLE_GRPC)
set(REFLECTION_PROTO "${CMAKE_CURRENT_SOURCE_DIR}/proto/reflection.proto")
set(BRIDGE_GEN_DIR "${CMAKE_CURRENT_BINARY_DIR}/generated-proto")
file(MAKE_DIRECTORY "${BRIDGE_GEN_DIR}")

set(REFLECTION_PB_CC   "${BRIDGE_GEN_DIR}/reflection.pb.cc")
set(REFLECTION_PB_H    "${BRIDGE_GEN_DIR}/reflection.pb.h")
set(REFLECTION_GRPC_CC "${BRIDGE_GEN_DIR}/reflection.grpc.pb.cc")
set(REFLECTION_GRPC_H  "${BRIDGE_GEN_DIR}/reflection.grpc.pb.h")

add_custom_command(
  OUTPUT "${REFLECTION_PB_CC}" "${REFLECTION_PB_H}"
         "${REFLECTION_GRPC_CC}" "${REFLECTION_GRPC_H}"
  COMMAND ${Protobuf_PROTOC_EXECUTABLE}
          --proto_path=${CMAKE_CURRENT_SOURCE_DIR}/proto
          --cpp_out=${BRIDGE_GEN_DIR}
          --grpc_out=${BRIDGE_GEN_DIR}
          --plugin=protoc-gen-grpc=$<TARGET_FILE:gRPC::grpc_cpp_plugin>
          ${REFLECTION_PROTO}
  DEPENDS "${REFLECTION_PROTO}"
  COMMENT "Generating gRPC reflection protobuf + gRPC C++")

add_library(bpm-query-proto STATIC "${REFLECTION_PB_CC}" "${REFLECTION_GRPC_CC}")
target_link_libraries(bpm-query-proto PUBLIC protobuf::libprotobuf gRPC::grpc++)
target_include_directories(bpm-query-proto PUBLIC "${BRIDGE_GEN_DIR}" ${Protobuf_INCLUDE_DIRS})
set_target_properties(bpm-query-proto PROPERTIES POSITION_INDEPENDENT_CODE ON)

endif()

add_library(redis-pvxs-ioc-core STATIC
  src/source_health.cpp
  src/source_time.cpp
  src/access_control.cpp
  src/config.cpp
  src/secrets.cpp
  src/config_diff.cpp
  src/discovery.cpp
  src/util.cpp
  src/alarm_publisher.cpp
  src/alarm_worker.cpp
  src/ntndarray.cpp
  src/runtime.cpp
  src/operation_queue.cpp
  src/app.cpp
  src/pv_registry.cpp
  src/gateway_pv.cpp
  ${REDIS_ADAPTER_SOURCES}
)

target_include_directories(redis-pvxs-ioc-core
  PUBLIC
    ${CMAKE_SOURCE_DIR}/include
    ${CMAKE_BINARY_DIR}/generated/include
    ${EPICS_BASE}/include
    ${EPICS_BASE}/include/${EPICS_COMPILER_DIR}
    ${EPICS_BASE}/include/${EPICS_OS_DIR}
    ${PVXS_ROOT}/include
    ${PVXS_EXTRA_INCLUDE_DIRS}
    ${REDIS_ADAPTER_INCLUDE_DIRS}
)

target_link_libraries(redis-pvxs-ioc-core
  PUBLIC
    yaml-cpp
    ${REDIS_ADAPTER_LIBRARIES}
    ${EPICS_BASE_LIB}/libCom${SHARED_LIB_EXT}
    ${PVXS_LIB}/libpvxs${SHARED_LIB_EXT}
    ${PVXS_EXTRA_LINK_LIBS}
)

target_compile_definitions(redis-pvxs-ioc-core PUBLIC
  REDIS_PVXS_IOC_ENABLE_GRPC=$<BOOL:${REDIS_PVXS_IOC_ENABLE_GRPC}>
  REDIS_PVXS_IOC_ENABLE_CHANNELFINDER=$<BOOL:${REDIS_PVXS_IOC_ENABLE_CHANNELFINDER}>)
if(REDIS_PVXS_IOC_ENABLE_GRPC)
  target_sources(redis-pvxs-ioc-core PRIVATE src/grpc_bridge.cpp src/rpc_pv.cpp)
  target_link_libraries(redis-pvxs-ioc-core PUBLIC bpm-query-proto)
endif()

include(CheckCXXSourceCompiles)
# The proxy uses repository-owned extensions to the existing pinned PVXS.
# Check the installed header and library together, rejecting mixed/unpatched
# externally supplied PVXS_ROOT trees before compiling the runtime.
set(CMAKE_REQUIRED_INCLUDES "${PVXS_ROOT}/include" "${EPICS_BASE}/include"
  "${EPICS_BASE}/include/${EPICS_COMPILER_DIR}" "${EPICS_BASE}/include/${EPICS_OS_DIR}")
set(CMAKE_REQUIRED_LIBRARIES "${PVXS_LIB}/libpvxs${SHARED_LIB_EXT}" "${EPICS_BASE_LIB}/libCom${SHARED_LIB_EXT}")
# Recheck if a configured build is pointed at another dependency tree.
unset(REDIS_PVXS_IOC_HAS_PROXY_API CACHE)
check_cxx_source_compiles("#include <pvxs/version.h>\n#if !defined(PVXS_XRM_PROXY_API) || PVXS_XRM_PROXY_API != 1\n#error Missing project proxy API\n#endif\nint main() { return pvxs::xrmProxyApiVersion() != 1; }" REDIS_PVXS_IOC_HAS_PROXY_API)
unset(CMAKE_REQUIRED_INCLUDES)
unset(CMAKE_REQUIRED_LIBRARIES)
if(NOT REDIS_PVXS_IOC_HAS_PROXY_API)
  message(FATAL_ERROR "PVXS_ROOT must contain the project-owned proxy extensions. Apply patches/pvxs with scripts/apply-pvxs-patches.py and rebuild PVXS; see docs/building-from-source.md.")
endif()

add_executable(redis-pvxs-ioc src/main.cpp)
target_link_libraries(redis-pvxs-ioc PRIVATE redis-pvxs-ioc-core)

add_library(xrm-demux STATIC tools/xrm_demux.cpp)
target_include_directories(xrm-demux PUBLIC ${CMAKE_SOURCE_DIR}/tools)
target_link_libraries(xrm-demux PUBLIC redis-pvxs-ioc-core)
add_library(xrm-capture STATIC tools/xrm_capture.cpp)
target_include_directories(xrm-capture PUBLIC ${CMAKE_SOURCE_DIR}/tools)
target_link_libraries(xrm-capture PUBLIC xrm-demux)
add_executable(xrm-proxy tools/xrm_proxy.cpp)
target_link_libraries(xrm-proxy PRIVATE xrm-capture)
install(TARGETS xrm-proxy RUNTIME DESTINATION bin)

if(REDIS_PVXS_IOC_ENABLE_CHANNELFINDER)
  add_library(redis-pvxs-channelfinder STATIC src/channelfinder.cpp)
  target_link_libraries(redis-pvxs-channelfinder PUBLIC redis-pvxs-ioc-core)
  add_executable(redis-pvxs-channelfinder-sync tools/channelfinder_sync.cpp)
  target_link_libraries(redis-pvxs-channelfinder-sync PRIVATE redis-pvxs-channelfinder CURL::libcurl)
  install(TARGETS redis-pvxs-channelfinder-sync RUNTIME DESTINATION bin)
endif()

add_executable(redis-pvxs-access-benchmark tools/access_benchmark.cpp)
target_link_libraries(redis-pvxs-access-benchmark PRIVATE redis-pvxs-ioc-core)
add_executable(stream_capacity tools/stream_capacity.cpp)
target_link_libraries(stream_capacity PRIVATE redis-pvxs-ioc-core)

# Qualification helpers stay in the builder, not the published runtime image.
add_executable(startup_burst tools/startup_burst.cpp)
target_link_libraries(startup_burst PRIVATE redis-pvxs-ioc-core)
add_executable(qualification_probe tools/qualification_probe.cpp)
target_link_libraries(qualification_probe PRIVATE redis-pvxs-ioc-core)

install(TARGETS redis-pvxs-ioc RUNTIME DESTINATION bin)

if(REDIS_PVXS_IOC_BUILD_TESTS)
  enable_testing()
  find_package(Threads REQUIRED)

  add_executable(operation_queue_tests tests/operation_queue_tests.cpp src/operation_queue.cpp)
  target_include_directories(operation_queue_tests PRIVATE ${CMAKE_SOURCE_DIR}/include
    ${EPICS_BASE}/include ${EPICS_BASE}/include/${EPICS_COMPILER_DIR} ${EPICS_BASE}/include/${EPICS_OS_DIR})
  target_link_libraries(operation_queue_tests PRIVATE Threads::Threads ${EPICS_BASE_LIB}/libCom${SHARED_LIB_EXT})
  target_compile_options(operation_queue_tests PRIVATE -UNDEBUG)
  add_test(NAME operation_queue_tests COMMAND operation_queue_tests)
  set_tests_properties(operation_queue_tests PROPERTIES TIMEOUT 15)

  add_executable(endpoint_tests tests/endpoint_tests.cpp)
  target_link_libraries(endpoint_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(endpoint_tests PRIVATE -UNDEBUG)
  add_test(NAME endpoint_tests COMMAND endpoint_tests)
  set_tests_properties(endpoint_tests PROPERTIES TIMEOUT 15)
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  find_program(REDIS_SERVER_EXECUTABLE redis-server REQUIRED)
  add_test(NAME pvxs_patch_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/pvxs_patch_tests.py --source ${PVXS_ROOT})
  set_tests_properties(pvxs_patch_tests PROPERTIES TIMEOUT 30)
  add_executable(xrm_demux_tests tests/xrm_demux_tests.cpp)
  target_link_libraries(xrm_demux_tests PRIVATE xrm-demux)
  target_compile_options(xrm_demux_tests PRIVATE -UNDEBUG)
  add_test(NAME xrm_demux_tests COMMAND xrm_demux_tests)
  set_tests_properties(xrm_demux_tests PROPERTIES TIMEOUT 15)
  add_executable(xrm_capture_tests tests/xrm_capture_tests.cpp)
  target_link_libraries(xrm_capture_tests PRIVATE xrm-capture)
  target_compile_options(xrm_capture_tests PRIVATE -UNDEBUG)
  add_test(NAME xrm_capture_tests COMMAND xrm_capture_tests)
  set_tests_properties(xrm_capture_tests PROPERTIES TIMEOUT 15)
  add_executable(xrm_capture_pva_probe tests/xrm_capture_pva_probe.cpp)
  target_link_libraries(xrm_capture_pva_probe PRIVATE redis-pvxs-ioc-core)
  if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    add_test(NAME base_access_link COMMAND bash ${CMAKE_SOURCE_DIR}/tests/base_access_link.sh ${EPICS_BASE})
    set_tests_properties(base_access_link PROPERTIES TIMEOUT 30)
  endif()
  add_test(NAME rc_xrm_recovery_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    --timeout 180 -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/rc_xrm_recovery_e2e.py
    --bin-dir $<TARGET_FILE_DIR:redis-pvxs-ioc> --case single)
  set_tests_properties(rc_xrm_recovery_e2e PROPERTIES TIMEOUT 200)
  add_executable(xrm_event_tests tests/xrm_event_tests.cpp)
  target_include_directories(xrm_event_tests PRIVATE tools)
  target_compile_options(xrm_event_tests PRIVATE -UNDEBUG)
  add_test(NAME xrm_event_tests COMMAND xrm_event_tests)
  set_tests_properties(xrm_event_tests PROPERTIES TIMEOUT 15)
  add_executable(xrm_event_demux_tests tests/xrm_event_demux_tests.cpp)
  target_link_libraries(xrm_event_demux_tests PRIVATE xrm-demux)
  target_compile_options(xrm_event_demux_tests PRIVATE -UNDEBUG)
  add_test(NAME xrm_event_demux_tests COMMAND xrm_event_demux_tests)
  set_tests_properties(xrm_event_demux_tests PROPERTIES TIMEOUT 15)
  add_executable(xrm_demux_redis_tests tests/xrm_demux_redis_tests.cpp)
  target_link_libraries(xrm_demux_redis_tests PRIVATE xrm-demux)
  target_compile_options(xrm_demux_redis_tests PRIVATE -UNDEBUG)
  add_test(NAME xrm_demux_redis_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:xrm_demux_redis_tests>)
  set_tests_properties(xrm_demux_redis_tests PROPERTIES TIMEOUT 45)
  add_test(NAME xrm_proxy_cli_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/xrm_proxy_cli_tests.py $<TARGET_FILE:xrm-proxy>)
  set_tests_properties(xrm_proxy_cli_tests PROPERTIES TIMEOUT 40)
  add_test(NAME xrm_capture_integration COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    --timeout 150
    -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/xrm_capture_integration.py
    --sidecar $<TARGET_FILE:xrm-proxy> --ioc $<TARGET_FILE:redis-pvxs-ioc>
    --pva-probe $<TARGET_FILE:xrm_capture_pva_probe>)
  set_tests_properties(xrm_capture_integration PROPERTIES TIMEOUT 180)
  add_executable(xrm_proxy_integration_fixture tests/xrm_proxy_integration_fixture.cpp)
  target_link_libraries(xrm_proxy_integration_fixture PRIVATE redis-pvxs-ioc-core)
  target_compile_options(xrm_proxy_integration_fixture PRIVATE -UNDEBUG)
  add_test(NAME xrm_proxy_integration COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    --timeout 220
    -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/xrm_proxy_integration.py
    --fixture $<TARGET_FILE:xrm_proxy_integration_fixture>
    --ioc $<TARGET_FILE:redis-pvxs-ioc> --sidecar $<TARGET_FILE:xrm-proxy>)
  set_tests_properties(xrm_proxy_integration PROPERTIES TIMEOUT 240)
  set(PVA_NATIVE_REFERENCE_EXECUTABLE "" CACHE FILEPATH
    "Optional independent stock PVA qualification peer (test-only)")
  if(PVA_NATIVE_REFERENCE_EXECUTABLE)
    if(NOT EXISTS "${PVA_NATIVE_REFERENCE_EXECUTABLE}")
      message(FATAL_ERROR "PVA_NATIVE_REFERENCE_EXECUTABLE does not exist")
    endif()
    add_test(NAME pva_native_reference_e2e COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_SOURCE_DIR}/tests/pva_native_reference_e2e.py
      --native ${PVA_NATIVE_REFERENCE_EXECUTABLE}
      --fixture $<TARGET_FILE:xrm_proxy_integration_fixture>)
    set_tests_properties(pva_native_reference_e2e PROPERTIES TIMEOUT 180)
  endif()
  add_executable(qualification_probe_fixture tests/qualification_probe_fixture.cpp)
  target_link_libraries(qualification_probe_fixture PRIVATE redis-pvxs-ioc-core)
  add_test(NAME qualification_probe_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/qualification_probe_e2e.py
    --fixture $<TARGET_FILE:qualification_probe_fixture> --probe $<TARGET_FILE:qualification_probe>)
  set_tests_properties(qualification_probe_e2e PROPERTIES TIMEOUT 25)
  add_executable(gateway_pva_tests tests/gateway_pva_tests.cpp)
  target_link_libraries(gateway_pva_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(gateway_pva_tests PRIVATE -UNDEBUG)
  add_test(NAME gateway_pva_tests COMMAND gateway_pva_tests)
  set_tests_properties(gateway_pva_tests PROPERTIES TIMEOUT 45)
  add_executable(gateway_app_tests tests/gateway_app_tests.cpp)
  target_link_libraries(gateway_app_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(gateway_app_tests PRIVATE -UNDEBUG)
  add_test(NAME gateway_app_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:gateway_app_tests>)
  set_tests_properties(gateway_app_tests PROPERTIES TIMEOUT 75)
  if(REDIS_PVXS_IOC_ENABLE_GRPC)
    set(RPC_FIXTURE_PROTO "${CMAKE_SOURCE_DIR}/tests/rpc_fixture.proto")
    set(RPC_FIXTURE_DIR "${CMAKE_BINARY_DIR}/rpc-fixture")
    file(MAKE_DIRECTORY "${RPC_FIXTURE_DIR}")
    add_custom_command(
      OUTPUT "${RPC_FIXTURE_DIR}/rpc_fixture.pb.cc" "${RPC_FIXTURE_DIR}/rpc_fixture.pb.h"
             "${RPC_FIXTURE_DIR}/rpc_fixture.grpc.pb.cc" "${RPC_FIXTURE_DIR}/rpc_fixture.grpc.pb.h"
      COMMAND ${Protobuf_PROTOC_EXECUTABLE} --proto_path=${CMAKE_SOURCE_DIR}/tests
              --cpp_out=${RPC_FIXTURE_DIR} --grpc_out=${RPC_FIXTURE_DIR}
              --plugin=protoc-gen-grpc=$<TARGET_FILE:gRPC::grpc_cpp_plugin> ${RPC_FIXTURE_PROTO}
      DEPENDS "${RPC_FIXTURE_PROTO}")
    add_executable(rpc_fixture tests/rpc_fixture.cpp
      "${RPC_FIXTURE_DIR}/rpc_fixture.pb.cc" "${RPC_FIXTURE_DIR}/rpc_fixture.grpc.pb.cc")
    target_include_directories(rpc_fixture PRIVATE "${RPC_FIXTURE_DIR}")
    target_link_libraries(rpc_fixture PRIVATE protobuf::libprotobuf gRPC::grpc++ gRPC::grpc++_reflection)
    add_test(NAME endpoint_rpc_e2e COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --
      ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/endpoint_rpc_e2e.py
      --ioc $<TARGET_FILE:redis-pvxs-ioc> --fixture $<TARGET_FILE:rpc_fixture>
      --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget
      --pvxcall ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxcall)
    set_tests_properties(endpoint_rpc_e2e PROPERTIES TIMEOUT 75)
    add_executable(rpc_argument_tests tests/rpc_argument_tests.cpp)
    target_compile_options(rpc_argument_tests PRIVATE -UNDEBUG)
    target_link_libraries(rpc_argument_tests PRIVATE redis-pvxs-ioc-core)
    add_executable(rpc_runtime_tests tests/rpc_runtime_tests.cpp)
    target_compile_options(rpc_runtime_tests PRIVATE -UNDEBUG)
    target_link_libraries(rpc_runtime_tests PRIVATE redis-pvxs-ioc-core)
    add_test(NAME rpc_hardening_e2e COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --
      ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/rpc_hardening_e2e.py
      --ioc $<TARGET_FILE:redis-pvxs-ioc> --fixture $<TARGET_FILE:rpc_fixture>
      --arguments-fixture $<TARGET_FILE:rpc_argument_tests>
      --runtime-fixture $<TARGET_FILE:rpc_runtime_tests>
      --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget
      --pvxcall ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxcall)
    set_tests_properties(rpc_hardening_e2e PROPERTIES TIMEOUT 75)
    add_test(NAME rpc_recovery_e2e COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --
      ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/rpc_recovery_e2e.py
      --ioc $<TARGET_FILE:redis-pvxs-ioc> --fixture $<TARGET_FILE:rpc_fixture>
      --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget
      --pvxcall ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxcall)
    set_tests_properties(rpc_recovery_e2e PROPERTIES TIMEOUT 60)
  endif()
  add_test(NAME config_cli_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/config_cli_tests.py $<TARGET_FILE:redis-pvxs-ioc>)
  set_tests_properties(config_cli_tests PROPERTIES TIMEOUT 60)
  add_test(NAME qualification_config_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/qualification_config_tests.py --ioc $<TARGET_FILE:redis-pvxs-ioc>)
  set_tests_properties(qualification_config_tests PROPERTIES TIMEOUT 30)
  add_test(NAME secret_files_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --
    ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/secret_files_e2e.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc> --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget)
  set_tests_properties(secret_files_e2e PROPERTIES TIMEOUT 45)
  add_executable(rc_consumers_tests tests/rc_consumers_tests.cpp)
  target_link_libraries(rc_consumers_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(rc_consumers_tests PRIVATE -UNDEBUG)
  add_test(NAME rc_consumers_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:rc_consumers_tests>)
  set_tests_properties(rc_consumers_tests PROPERTIES TIMEOUT 75)

  add_test(NAME rc_burst_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/rc_burst_tools_test.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc> --client $<TARGET_FILE:startup_burst>)
  set_tests_properties(rc_burst_e2e PROPERTIES TIMEOUT 60)

  add_test(NAME rc_fleet_tools_test COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/rc_fleet_tools_test.py)
  set_tests_properties(rc_fleet_tools_test PROPERTIES TIMEOUT 15)
  add_test(NAME rc_scale_tools_test COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/rc_scale_tools_test.py)
  set_tests_properties(rc_scale_tools_test PROPERTIES TIMEOUT 15)
  add_test(NAME rc_scale_profiles COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/rc_scale_profiles.py --ioc $<TARGET_FILE:redis-pvxs-ioc>)
  # Instrumented YAML parsing can take over three minutes across all four
  # catalogs. This offline check has no effect on the PVA timing limits.
  if(CMAKE_CXX_FLAGS MATCHES "-fsanitize=")
    set_tests_properties(rc_scale_profiles PROPERTIES TIMEOUT 480)
  else()
    set_tests_properties(rc_scale_profiles PROPERTIES TIMEOUT 180)
  endif()
  add_test(NAME rc_scale_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    --notify-keyspace-events Kt --timeout 270 -- ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/rc_scale_profiles.py --ioc $<TARGET_FILE:redis-pvxs-ioc>
    --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget)
  set_tests_properties(rc_scale_e2e PROPERTIES TIMEOUT 300 RUN_SERIAL TRUE)

  add_executable(runtime_tests tests/runtime_tests.cpp)
  target_link_libraries(runtime_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(runtime_tests PRIVATE -UNDEBUG)
  add_test(NAME runtime_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:runtime_tests>)
  set_tests_properties(runtime_tests PROPERTIES TIMEOUT 75)

  add_executable(reload_monitor_tests tests/reload_monitor_tests.cpp)
  target_link_libraries(reload_monitor_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(reload_monitor_tests PRIVATE -UNDEBUG)
  add_test(NAME reload_monitor_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:reload_monitor_tests>)
  set_tests_properties(reload_monitor_tests PROPERTIES TIMEOUT 30)

  add_executable(source_health_tests tests/source_health_tests.cpp)
  target_link_libraries(source_health_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(source_health_tests PRIVATE -UNDEBUG)
  add_test(NAME source_health_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:source_health_tests>)
  set_tests_properties(source_health_tests PROPERTIES TIMEOUT 75)
  add_executable(source_health_pva_tests tests/source_health_pva_tests.cpp)
  target_link_libraries(source_health_pva_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(source_health_pva_tests PRIVATE -UNDEBUG)
  add_test(NAME source_health_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --
    ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/source_health_e2e.py
    --redis-server ${REDIS_SERVER_EXECUTABLE} --fixture $<TARGET_FILE:source_health_pva_tests>)
  set_tests_properties(source_health_e2e PROPERTIES TIMEOUT 75)

  add_executable(operation_runtime_tests tests/operation_runtime_tests.cpp)
  target_link_libraries(operation_runtime_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(operation_runtime_tests PRIVATE -UNDEBUG)
  add_test(NAME operation_runtime_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:operation_runtime_tests>)
  set_tests_properties(operation_runtime_tests PROPERTIES TIMEOUT 75)

  add_executable(dispatch_denial_audit_tests tests/dispatch_denial_audit_tests.cpp)
  target_link_libraries(dispatch_denial_audit_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(dispatch_denial_audit_tests PRIVATE -UNDEBUG)
  add_test(NAME dispatch_denial_audit_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:dispatch_denial_audit_tests>)
  set_tests_properties(dispatch_denial_audit_tests PROPERTIES TIMEOUT 60)

  add_executable(pv_registry_tests tests/pv_registry_tests.cpp)
  target_link_libraries(pv_registry_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(pv_registry_tests PRIVATE -UNDEBUG)
  add_test(NAME pv_registry_tests COMMAND pv_registry_tests)
  set_tests_properties(pv_registry_tests PROPERTIES TIMEOUT 20)
  add_executable(registry_runtime_tests tests/registry_runtime_tests.cpp)
  target_link_libraries(registry_runtime_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(registry_runtime_tests PRIVATE -UNDEBUG)
  add_test(NAME registry_runtime_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:registry_runtime_tests>)
  set_tests_properties(registry_runtime_tests PROPERTIES TIMEOUT 75)
  add_executable(transaction_tests tests/transaction_tests.cpp)
  target_link_libraries(transaction_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(transaction_tests PRIVATE -UNDEBUG)
  add_test(NAME transaction_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:transaction_tests>)
  set_tests_properties(transaction_tests PROPERTIES TIMEOUT 75)

  add_test(NAME reload_resources_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --notify-keyspace-events Kt --
    ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/reload_resources_e2e.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc>
    --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget
    --pvxput ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxput)
  set_tests_properties(reload_resources_e2e PROPERTIES TIMEOUT 75)

  add_test(NAME discovery_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/discovery_e2e.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc> --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget)
  set_tests_properties(discovery_e2e PROPERTIES TIMEOUT 75)

  add_executable(discovery_tests tests/discovery_tests.cpp)
  target_link_libraries(discovery_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(discovery_tests PRIVATE -UNDEBUG)
  add_test(NAME discovery_tests COMMAND discovery_tests)
  set_tests_properties(discovery_tests PROPERTIES TIMEOUT 15)

  add_executable(config_tests tests/config_tests.cpp)
  target_link_libraries(config_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(config_tests PRIVATE -UNDEBUG)
  add_test(NAME config_tests COMMAND config_tests)

  add_executable(source_time_tests tests/source_time_tests.cpp)
  target_link_libraries(source_time_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(source_time_tests PRIVATE -UNDEBUG)
  add_test(NAME source_time_tests COMMAND source_time_tests)
  set_tests_properties(source_time_tests PROPERTIES TIMEOUT 15)

  add_executable(access_control_tests tests/access_control_tests.cpp)
  target_link_libraries(access_control_tests PRIVATE redis-pvxs-ioc-core)
  add_test(NAME access_control_tests COMMAND access_control_tests)

  add_executable(access_runtime_tests tests/access_runtime_tests.cpp)
  target_link_libraries(access_runtime_tests PRIVATE redis-pvxs-ioc-core)
  add_test(NAME access_runtime_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/access_audit_logs.py $<TARGET_FILE:access_runtime_tests>)

  add_executable(model_tests tests/model_tests.cpp)
  target_link_libraries(model_tests PRIVATE redis-pvxs-ioc-core)
  add_test(NAME model_tests COMMAND model_tests)

  add_executable(ntndarray_tests tests/ntndarray_tests.cpp)
  target_link_libraries(ntndarray_tests PRIVATE redis-pvxs-ioc-core)
  add_test(NAME ntndarray_tests COMMAND ntndarray_tests)
  add_executable(ntndarray_runtime_tests tests/ntndarray_runtime_tests.cpp)
  target_link_libraries(ntndarray_runtime_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(ntndarray_runtime_tests PRIVATE -UNDEBUG)
  add_test(NAME ntndarray_runtime_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:ntndarray_runtime_tests>)
  set_tests_properties(ntndarray_runtime_tests PROPERTIES TIMEOUT 45)
  foreach(_reader_test runtime_tests reload_monitor_tests ntndarray_runtime_tests source_health_tests)
    add_test(NAME ${_reader_test}_keyspace COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
      --notify-keyspace-events Kt -- $<TARGET_FILE:${_reader_test}> --keyspace)
    set_tests_properties(${_reader_test}_keyspace PROPERTIES TIMEOUT 75)
  endforeach()
  add_executable(keyspace_notification_recovery tests/keyspace_notification_recovery.cpp)
  target_link_libraries(keyspace_notification_recovery PRIVATE redis-pvxs-ioc-core)
  add_test(NAME keyspace_notification_recovery COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    --notify-keyspace-events Kt --timeout 30 -- $<TARGET_FILE:keyspace_notification_recovery>)
  set_tests_properties(keyspace_notification_recovery PROPERTIES TIMEOUT 45)
  add_executable(ndarray_transfer tests/ndarray_transfer.cpp)
  target_link_libraries(ndarray_transfer PRIVATE redis-pvxs-ioc-core)
  add_test(NAME ndarray_transfer_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/ndarray_transfer_e2e.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc> --client $<TARGET_FILE:ndarray_transfer>)
  set_tests_properties(ndarray_transfer_e2e PROPERTIES TIMEOUT 30)
  add_test(NAME stream_capacity_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/stream_capacity_e2e.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc> --client $<TARGET_FILE:stream_capacity>)
  set_tests_properties(stream_capacity_e2e PROPERTIES TIMEOUT 40)
  add_test(NAME stream_capacity_report_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/tests/stream_capacity_report_test.py)
  set_tests_properties(stream_capacity_report_tests PROPERTIES TIMEOUT 15)

  add_executable(alarm_publisher_tests tests/alarm_publisher_tests.cpp)
  target_link_libraries(alarm_publisher_tests PRIVATE redis-pvxs-ioc-core)
  add_test(NAME alarm_publisher_tests COMMAND alarm_publisher_tests)

  add_executable(alarm_delivery_tests tests/alarm_delivery_tests.cpp)
  target_link_libraries(alarm_delivery_tests PRIVATE redis-pvxs-ioc-core)
  target_compile_options(alarm_delivery_tests PRIVATE -UNDEBUG)
  add_test(NAME alarm_delivery_tests COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE}
    -- $<TARGET_FILE:alarm_delivery_tests>)
  set_tests_properties(alarm_delivery_tests PROPERTIES TIMEOUT 30)
  add_test(NAME alarm_recovery_e2e COMMAND ${Python3_EXECUTABLE}
    ${CMAKE_SOURCE_DIR}/scripts/run-with-redis.py --redis-server ${REDIS_SERVER_EXECUTABLE} --
    ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/alarm_recovery_e2e.py
    --ioc $<TARGET_FILE:redis-pvxs-ioc>
    --pvxget ${PVXS_ROOT}/bin/${EPICS_HOST_ARCH}/pvxget)
  set_tests_properties(alarm_recovery_e2e PROPERTIES TIMEOUT 30)

  if(REDIS_PVXS_IOC_ENABLE_CHANNELFINDER)
    add_executable(channelfinder_tests tests/channelfinder_tests.cpp)
    target_link_libraries(channelfinder_tests PRIVATE redis-pvxs-channelfinder)
  target_compile_options(channelfinder_tests PRIVATE -UNDEBUG)
    target_compile_options(channelfinder_tests PRIVATE -UNDEBUG)
    add_test(NAME channelfinder_tests COMMAND channelfinder_tests)
    add_test(NAME channelfinder_http_tests COMMAND ${Python3_EXECUTABLE}
      ${CMAKE_SOURCE_DIR}/tests/channelfinder_http_tests.py $<TARGET_FILE:redis-pvxs-channelfinder-sync>)
    set_tests_properties(channelfinder_http_tests PROPERTIES TIMEOUT 30)
  endif()

  # redis-plus-plus supplies a default Release build type when callers don't
  # specify one.  These small test executables use assert() as their test
  # primitive, so keep assertions active even in that configuration.
  foreach(_test_target
      config_tests
      access_control_tests
      access_runtime_tests
      model_tests
      ntndarray_tests
      alarm_publisher_tests)
    target_compile_options(${_test_target} PRIVATE -UNDEBUG)
    set_tests_properties(${_test_target} PROPERTIES TIMEOUT 60)
  endforeach()
endif()
