# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
# Native engine tests: no device, QNN library or model needed, only the QNN SDK headers
# (QNN_SDK_ROOT). Built and run by tests/test_zero_copy_io.py; by hand:
#   cmake -S tests/native -B build/native-tests
#   cmake --build build/native-tests --config Release
#   build/native-tests/Release/zero_copy_io_engine_test dynamic-output
cmake_minimum_required(VERSION 3.16)
project(appbuilder_native_tests CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if (NOT DEFINED ENV{QNN_SDK_ROOT} OR NOT EXISTS "$ENV{QNN_SDK_ROOT}/include/QNN/QnnTypes.h")
  message(FATAL_ERROR "QNN_SDK_ROOT must point to a QNN/QAIRT SDK (include/QNN/QnnTypes.h).")
endif()
file(TO_CMAKE_PATH "$ENV{QNN_SDK_ROOT}" QNN_SDK_ROOT)

get_filename_component(APPBUILDER_SRC "${CMAKE_CURRENT_SOURCE_DIR}/../../src" ABSOLUTE)

# The engine sources of the appbuilder library (see src/CMakeLists.txt; no optional engines).
set(ENGINE_SOURCES
    QnnInferenceEngine.cpp
    Log/Logger.cpp
    Log/LogUtils.cpp
    PAL/src/common/GetOpt.cpp
    PAL/src/common/StringOp.cpp
    Utils/DataUtil.cpp
    Utils/DynamicLoadUtil.cpp
    Utils/IOTensor.cpp
    Utils/QnnDlcUtils.cpp
    Utils/QnnAppUtils.cpp
    WrapperUtils/QnnWrapperUtils.cpp
    LibAppBuilder.cpp
    Lora.cpp)
if (WIN32)
  list(APPEND ENGINE_SOURCES
       PAL/src/windows/Common.cpp
       PAL/src/windows/Directory.cpp
       PAL/src/windows/DynamicLoading.cpp
       PAL/src/windows/FileOp.cpp
       PAL/src/windows/Path.cpp)
else()
  list(APPEND ENGINE_SOURCES
       PAL/src/linux/Directory.cpp
       PAL/src/linux/DynamicLoading.cpp
       PAL/src/linux/FileOp.cpp
       PAL/src/linux/Path.cpp)
endif()
list(TRANSFORM ENGINE_SOURCES PREPEND "${APPBUILDER_SRC}/")
# LibAppBuilder.cpp has an (empty, unused) main(); rename it so that the test's main() is the one.
set_source_files_properties("${APPBUILDER_SRC}/LibAppBuilder.cpp" PROPERTIES
                            COMPILE_DEFINITIONS "main=libappbuilder_unused_main")

add_executable(zero_copy_io_engine_test test_zero_copy_io_engine.cpp ${ENGINE_SOURCES})
target_include_directories(zero_copy_io_engine_test PRIVATE
                           "${APPBUILDER_SRC}"
                           "${APPBUILDER_SRC}/CachingUtil"
                           "${APPBUILDER_SRC}/Log"
                           "${APPBUILDER_SRC}/PAL/include"
                           "${APPBUILDER_SRC}/Utils"
                           "${APPBUILDER_SRC}/WrapperUtils"
                           "${APPBUILDER_SRC}/SVC"
                           "${QNN_SDK_ROOT}/include/QNN")
# DLL_EXPORTS: the engine is compiled into the test like into the library (no dllimport).
target_compile_definitions(zero_copy_io_engine_test PRIVATE NOMINMAX DLL_EXPORTS)

if (MSVC)
  target_compile_options(zero_copy_io_engine_test PRIVATE /utf-8 /EHsc)
  target_link_libraries(zero_copy_io_engine_test PRIVATE Shlwapi Shell32)
else()
  find_package(Threads REQUIRED)
  target_link_libraries(zero_copy_io_engine_test PRIVATE Threads::Threads ${CMAKE_DL_LIBS})
  find_library(RT_LIBRARY rt)
  if (RT_LIBRARY)
    target_link_libraries(zero_copy_io_engine_test PRIVATE ${RT_LIBRARY})
  endif()
endif()
