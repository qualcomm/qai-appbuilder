//==============================================================================
//
// Copyright (c) 2023, Qualcomm Innovation Center, Inc. All rights reserved.
// 
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include <inttypes.h>
#include <atomic>

#include <cctype>
#include <cstdlib>
#include <cstring>
#include <string>
#include <fstream>
#include <iostream>

#include "DataUtil.hpp"
#include "Logger.hpp"
#include "PAL/Directory.hpp"
#include "PAL/FileOp.hpp"
#include "PAL/Path.hpp"
#include "PAL/StringOp.hpp"
#include "QnnDlcUtils.hpp"
#include "QnnInferenceEngine.hpp"
#include "QnnAppUtils.hpp"
#include "QnnWrapperUtils.hpp"

// zw.
#include "QnnTypeMacros.hpp"
#include "IOTensor.hpp"
#include "LibAppBuilder.hpp"
#include <set>
#include <exception>

#ifdef _WIN32
#include <windows.h>
#endif

//hst
#include <unordered_map>
#include <mutex>

using namespace qnn;
using namespace qnn::tools;
using namespace qnn::tools::iotensor;

static const int sg_lowerLatency  = 40;    // Should be used on V66 and above only
static const int sg_lowLatency    = 100;   // This will limit sleep modes available while running
static const int sg_highLatency   = 2000;
static std::set<uint32_t> sg_powerConfigIds = {};

// Zero-copy I/O of executeGraphsBuffers(): QNN reads the inputs from, and writes the outputs to, the
// caller's buffers directly instead of AppBuilder copying them into / out of the tensors' own buffers
// (a full extra copy of every input and output per inference; tens of MB for large models).
// On by default. Set QAI_APPBUILDER_ZERO_COPY_IO=0 (or off/false/no) to go back to the copying path.
// The variable is read once, at the first inference of the process; later changes have no effect.
static bool zeroCopyIoEnabled() {
  static const bool enabled = []() {
    const char* env = getenv("QAI_APPBUILDER_ZERO_COPY_IO");
    if (nullptr == env) {
      return true;
    }
    std::string value(env);
    for (auto& c : value) {
      c = static_cast<char>(::tolower(static_cast<unsigned char>(c)));
    }
    return !(value == "0" || value == "off" || value == "false" || value == "no");
  }();
  return enabled;
}

// True when messages of INFO level (or more verbose) are printed.
static inline bool infoLoggingActive() {
  return log::isLogInitialized() && log::getLogLevel() >= QNN_LOG_LEVEL_INFO;
}

// Externs from LibAppBuilder.cpp for deferred perf profile support.
extern std::mutex sg_perf_mutex;
extern std::string sg_perf_profile_value;
extern bool sg_perf_global;
extern QnnHtpDevice_Infrastructure_t *gs_htpInfra;

uint32_t getPowerConfigId() {
  std::lock_guard<std::mutex> lock(sg_perf_mutex);
  if (sg_powerConfigIds.size() > 0) {
    return *sg_powerConfigIds.begin();
  }
  return 1;
}

// Caller must already hold sg_perf_mutex (defined in LibAppBuilder.cpp, extern above).
std::vector<uint32_t> getAllPowerConfigIdsLocked() {
  return {sg_powerConfigIds.begin(), sg_powerConfigIds.end()};
}

std::vector<uint32_t> getAllPowerConfigIds() {
  std::lock_guard<std::mutex> lock(sg_perf_mutex);
  return getAllPowerConfigIdsLocked();
}


bool disableDcvs(QnnHtpDevice_PerfInfrastructure_t perfInfra, const std::vector<uint32_t>& contextIds) {
  bool ok = true;
  for (uint32_t cid : contextIds) {
    QnnHtpPerfInfrastructure_PowerConfig_t powerConfig;
    memset(&powerConfig, 0, sizeof(powerConfig));
    powerConfig.option                     = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
    powerConfig.dcvsV3Config.dcvsEnable    = 0;  // FALSE
    powerConfig.dcvsV3Config.setDcvsEnable = 1;
    powerConfig.dcvsV3Config.powerMode     = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_ADJUST_UP_DOWN;
    powerConfig.dcvsV3Config.contextId     = cid;

    const QnnHtpPerfInfrastructure_PowerConfig_t *powerConfigs[] = {&powerConfig, NULL};
    if (QNN_SUCCESS != perfInfra.setPowerConfig(cid, powerConfigs)) {
      QNN_ERROR("Failure in setPowerConfig() from disableDcvs, contextId=%u", cid);
      ok = false;
    }
  }
  return ok;
}

bool enableDcvs(QnnHtpDevice_PerfInfrastructure_t perfInfra, const std::vector<uint32_t>& contextIds) {
  bool ok = true;
  for (uint32_t cid : contextIds) {
    QnnHtpPerfInfrastructure_PowerConfig_t powerConfig;
    memset(&powerConfig, 0, sizeof(powerConfig));
    powerConfig.option                     = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
    powerConfig.dcvsV3Config.dcvsEnable    = 1;
    powerConfig.dcvsV3Config.setDcvsEnable = 1;
    powerConfig.dcvsV3Config.powerMode     = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_ADJUST_UP_DOWN;
    powerConfig.dcvsV3Config.contextId     = cid;

    const QnnHtpPerfInfrastructure_PowerConfig_t *powerConfigs[] = {&powerConfig, NULL};
    if (QNN_SUCCESS != perfInfra.setPowerConfig(cid, powerConfigs)) {
      QNN_ERROR("Failure in setPowerConfig() from enableDcvs, contextId=%u", cid);
      ok = false;
    }
  }
  return ok;
}

bool boostPerformance(QnnHtpDevice_PerfInfrastructure_t perfInfra, std::string perfProfile,
                       const std::vector<uint32_t>& contextIds) {
    QNN_INF("PERF::boostPerformance");

    for (uint32_t cid : contextIds) {
      // Initialize the power config and select the voltage corner values for the performance setting.
      QnnHtpPerfInfrastructure_PowerConfig_t powerConfig;
      memset(&powerConfig, 0, sizeof(powerConfig));

      powerConfig.option                     = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
      powerConfig.dcvsV3Config.dcvsEnable    = 0;
      powerConfig.dcvsV3Config.setDcvsEnable = 1;
      powerConfig.dcvsV3Config.contextId     = cid;

      // refer QnnHtpPerfInfrastructure.h
      powerConfig.dcvsV3Config.powerMode = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_PERFORMANCE_MODE;
      powerConfig.dcvsV3Config.setSleepLatency = 1;
      powerConfig.dcvsV3Config.setBusParams    = 1;
      powerConfig.dcvsV3Config.setCoreParams   = 1;
      powerConfig.dcvsV3Config.sleepDisable    = 0;
      powerConfig.dcvsV3Config.setSleepDisable = 0;

      if (perfProfile == "burst") {
          QNN_DEBUG("boostPerformance::perfProfile=burst, contextId=%u", cid);
          powerConfig.dcvsV3Config.sleepLatency            = sg_lowerLatency; // set dsp sleep latency ranges 10-65535 micro sec, refer hexagon sdk;
          powerConfig.dcvsV3Config.busVoltageCornerMin     = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
          powerConfig.dcvsV3Config.busVoltageCornerTarget  = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
          powerConfig.dcvsV3Config.busVoltageCornerMax     = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
          powerConfig.dcvsV3Config.coreVoltageCornerMin    = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
          powerConfig.dcvsV3Config.coreVoltageCornerTarget = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
          powerConfig.dcvsV3Config.coreVoltageCornerMax    = DCVS_VOLTAGE_VCORNER_MAX_VOLTAGE_CORNER;
      }
      else if(perfProfile == "high_performance") {
          QNN_DEBUG("boostPerformance::perfProfile=high_performance, contextId=%u", cid);
          powerConfig.dcvsV3Config.sleepLatency            = sg_lowLatency;
          powerConfig.dcvsV3Config.busVoltageCornerMin     = DCVS_VOLTAGE_VCORNER_TURBO;
          powerConfig.dcvsV3Config.busVoltageCornerTarget  = DCVS_VOLTAGE_VCORNER_TURBO;
          powerConfig.dcvsV3Config.busVoltageCornerMax     = DCVS_VOLTAGE_VCORNER_TURBO;
          powerConfig.dcvsV3Config.coreVoltageCornerMin    = DCVS_VOLTAGE_VCORNER_TURBO;
          powerConfig.dcvsV3Config.coreVoltageCornerTarget = DCVS_VOLTAGE_VCORNER_TURBO;
          powerConfig.dcvsV3Config.coreVoltageCornerMax    = DCVS_VOLTAGE_VCORNER_TURBO;
      }
      else {
          QNN_ERROR("Invalid performance profile %s to set power configs", perfProfile.c_str());
          return false;
      }

      // Set power config with different performance parameters
      const QnnHtpPerfInfrastructure_PowerConfig_t* powerConfigs[] = { &powerConfig, NULL };
      if (QNN_SUCCESS != perfInfra.setPowerConfig(cid, powerConfigs)) {
          QNN_ERROR("Failure in setPowerConfig() from boostPerformance, contextId=%u", cid);
          return false;
      }
    }

    return disableDcvs(perfInfra, contextIds);
}

bool resetPerformance(QnnHtpDevice_PerfInfrastructure_t perfInfra, const std::vector<uint32_t>& contextIds) {
    QNN_INF("PERF::resetPerformance");

    for (uint32_t cid : contextIds) {
      // Initialize the power config and select the voltage corner values for the performance setting.
      QnnHtpPerfInfrastructure_PowerConfig_t powerConfig;
      memset(&powerConfig, 0, sizeof(powerConfig));

      powerConfig.option                       = QNN_HTP_PERF_INFRASTRUCTURE_POWER_CONFIGOPTION_DCVS_V3;
      powerConfig.dcvsV3Config.dcvsEnable      = 1;
      powerConfig.dcvsV3Config.setDcvsEnable   = 1;
      powerConfig.dcvsV3Config.contextId       = cid;
      powerConfig.dcvsV3Config.sleepLatency    = sg_highLatency;
      powerConfig.dcvsV3Config.setSleepLatency = 1;
      powerConfig.dcvsV3Config.sleepDisable    = 0;
      powerConfig.dcvsV3Config.setSleepDisable = 0;
      powerConfig.dcvsV3Config.powerMode       = QNN_HTP_PERF_INFRASTRUCTURE_POWERMODE_POWER_SAVER_MODE;
      powerConfig.dcvsV3Config.busVoltageCornerMin     = DCVS_VOLTAGE_VCORNER_MIN_VOLTAGE_CORNER;
      powerConfig.dcvsV3Config.busVoltageCornerTarget  = DCVS_VOLTAGE_VCORNER_MIN_VOLTAGE_CORNER;
      powerConfig.dcvsV3Config.busVoltageCornerMax     = DCVS_VOLTAGE_VCORNER_MIN_VOLTAGE_CORNER;
      powerConfig.dcvsV3Config.setBusParams            = 1;
      powerConfig.dcvsV3Config.coreVoltageCornerMin    = DCVS_VOLTAGE_VCORNER_MIN_VOLTAGE_CORNER;
      powerConfig.dcvsV3Config.coreVoltageCornerTarget = DCVS_VOLTAGE_VCORNER_MIN_VOLTAGE_CORNER;
      powerConfig.dcvsV3Config.coreVoltageCornerMax    = DCVS_VOLTAGE_VCORNER_MIN_VOLTAGE_CORNER;
      powerConfig.dcvsV3Config.setCoreParams           = 1;

      // Set power config with different performance parameters
      const QnnHtpPerfInfrastructure_PowerConfig_t* powerConfigs[] = { &powerConfig, NULL };
      if (QNN_SUCCESS != perfInfra.setPowerConfig(cid, powerConfigs)) {
          QNN_ERROR("Failure in setPowerConfig() from resetPerformance, contextId=%u", cid);
          return false;
      }
    }

    return enableDcvs(perfInfra, contextIds);
}


// Default path where the outputs will be stored if outputPath is
// not supplied.
const std::string qnn_app::QnnInferenceEngine::s_defaultOutputPath = "./output/";

qnn_app::QnnInferenceEngine::QnnInferenceEngine(QnnFunctionPointers qnnFunctionPointers,
                                       std::string inputListPaths,
                                       std::string opPackagePaths,
                                       void* backendLibraryHandle,
                                       std::string outputPath,
                                       bool debug,
                                       iotensor::OutputDataType outputDataType,
                                       iotensor::InputDataType inputDataType,
                                       qnn_app::ProfilingLevel profilingLevel,
                                       bool dumpOutputs,
                                       std::string cachedBinaryPath,
                                       std::string saveBinaryName, 
                                       const std::vector<LoraAdapter>& lora_adapters,
									   std::string dlcPath,
									   MultiCoreDeviceConfig_t multiCoreDeviceConfig)
    : m_qnnFunctionPointers(qnnFunctionPointers),
      m_outputPath(outputPath),
      m_saveBinaryName(saveBinaryName),
      m_cachedBinaryPath(cachedBinaryPath),
      m_lora_adapters(lora_adapters),
      m_debug(debug),
      m_outputDataType(outputDataType),
      m_inputDataType(inputDataType),
      m_profilingLevel(profilingLevel),
      m_dumpOutputs(dumpOutputs),
      m_isBackendInitialized(false),
      m_isContextCreated(false),
	  m_dlcPath(dlcPath),
	  m_multiCoreDeviceConfig(multiCoreDeviceConfig)
{

  split(m_inputListPaths, inputListPaths, ',');
  split(m_opPackagePaths, opPackagePaths, ',');
  if(!dlcPath.empty()){
    size_t pos = dlcPath.find_last_of("\\/"); 
    m_outputPath = dlcPath.substr(0, pos);
    //printf("m_outputPath=%s\n", m_outputPath.c_str());
  }
  if (m_outputPath.empty()) {
    m_outputPath = s_defaultOutputPath;
  }

  if (!m_cachedBinaryPath.empty()) {
      m_runInCpu = false;   // Run *.bin in HTP.
      QNN_DEBUG("Run model on HTP.");
  }

#ifdef __linux__
  m_creatorPid = getpid();
#endif

  return;
}

// ---------------------------------------------------------------------------
// Unified, idempotent teardown — the SINGLE code path for releasing all QNN
// resources.  Both explicit ModelDestroyEx() and the destructor call this.
// ---------------------------------------------------------------------------
qnn_app::StatusCode qnn_app::QnnInferenceEngine::shutdown() noexcept {
  bool expected = false;
  if (!m_shutdownStarted.compare_exchange_strong(
          expected, true, std::memory_order_acq_rel, std::memory_order_acquire)) {
    std::unique_lock<std::mutex> lock(m_shutdownMutex);
    m_shutdownCv.wait(lock, [this] { return m_shutdownComplete; });
    return m_shutdownResult.load(std::memory_order_acquire);
  }

  StatusCode result = StatusCode::SUCCESS;
  const auto complete = [this, &result]() noexcept {
    m_shutdownResult.store(result, std::memory_order_release);
    {
      std::lock_guard<std::mutex> lock(m_shutdownMutex);
      m_shutdownComplete = true;
    }
    m_shutdownCv.notify_all();
    return result;
  };

#ifdef __linux__
  // Inherited from a forked parent: never call QNN teardown in the child.
  if (m_creatorPid > 0 && getpid() != m_creatorPid) return complete();
#endif

  auto step = [&result](auto&& fn) noexcept {
    try {
      if (fn() != StatusCode::SUCCESS) result = StatusCode::FAILURE;
    } catch (...) {
      result = StatusCode::FAILURE;
    }
  };

  step([this] { return tearDownInputAndOutputTensors(); });
  step([this] { return destroyPerformance(); });
  step([this] { return freeGraphs(); });

  if (m_isContextCreated || m_context != nullptr) {
    step([this] { return freeContext(); });
    m_context = nullptr;
    m_isContextCreated = false;
  }

  // ── 5. Device ──
  // Preserve AISW-149462 behaviour: freeDevice() intentionally does not
  // release the shared device handle. Device ownership/refcount policy is
  // independent of this exit-crash fix.
  step([this] { return freeDevice(); });

  // QAIRT 2.48: contextFree(context, profile) does not consume profile.
  // Therefore it must precede profileFree(profile).
  if (m_profileBackendHandle != nullptr) {
    try {
      if (m_qnnFunctionPointers.qnnInterface.profileFree == nullptr ||
          m_qnnFunctionPointers.qnnInterface.profileFree(m_profileBackendHandle) != QNN_PROFILE_NO_ERROR) {
        result = StatusCode::FAILURE;
      }
    } catch (...) {
      result = StatusCode::FAILURE;
    }
    m_profileBackendHandle = nullptr;
  }

  if (m_isBackendInitialized || m_backendHandle != nullptr) {
    try {
      if (m_qnnFunctionPointers.qnnInterface.backendFree == nullptr ||
          m_qnnFunctionPointers.qnnInterface.backendFree(m_backendHandle) != QNN_BACKEND_NO_ERROR) {
        result = StatusCode::FAILURE;
      }
    } catch (...) {
      result = StatusCode::FAILURE;
    }
    m_backendHandle = nullptr;
    m_isBackendInitialized = false;
  }

  if (m_logHandle != nullptr) {
    try {
      if (m_qnnFunctionPointers.qnnInterface.logFree == nullptr ||
          m_qnnFunctionPointers.qnnInterface.logFree(m_logHandle) != QNN_SUCCESS) {
        result = StatusCode::FAILURE;
      }
    } catch (...) {
      result = StatusCode::FAILURE;
    }
    m_logHandle = nullptr;
  }

  try {
    dlc_utils::freeDlcResources(m_qnnFunctionPointers.qnnSystemInterfaceHandle,
                                m_dlcHandle, m_dlcLogHandle);
  } catch (...) {
    result = StatusCode::FAILURE;
  }
  m_dlcHandle = nullptr;
  m_dlcLogHandle = nullptr;
  return complete();
}

qnn_app::QnnInferenceEngine::~QnnInferenceEngine() noexcept {
  (void)shutdown();
}

std::string qnn_app::QnnInferenceEngine::getBackendBuildId() {
  char* backendBuildId{nullptr};
  if (QNN_SUCCESS !=
      m_qnnFunctionPointers.qnnInterface.backendGetBuildId((const char**)&backendBuildId)) {
    QNN_ERROR("Unable to get build Id from the backend.");
  }
  return (backendBuildId == nullptr ? std::string("") : std::string(backendBuildId));
}

// Initialize QnnInferenceEngine. Things it does:
//  1. Create output directory
//  2. Read all input list paths provided
//      during creation.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::initialize() {
  // Create Output Directory
#ifndef __hexagon__
  if (m_dumpOutputs && !::pal::FileOp::checkFileExists(m_outputPath) &&
      !pal::Directory::makePath(m_outputPath)) {
    exitWithMessage("Could not create output directory: " + m_outputPath, EXIT_FAILURE);
  }
#endif
  // Read Input File List
  bool readSuccess;
  std::tie(m_inputFileLists, m_inputNameToIndex, readSuccess) = readInputLists(m_inputListPaths);
  if (!readSuccess) {
    exitWithMessage("Could not read input lists", EXIT_FAILURE);
  }
  // initialize logging in the backend
  if (log::isLogInitialized()) {
    auto logCallback = log::getLogCallback();
    auto logLevel    = log::getLogLevel();
    QNN_INFO("Initializing logging in the backend. Callback: [%p], Log Level: [%d]",
             logCallback,
             logLevel);
    if (QNN_SUCCESS !=
        m_qnnFunctionPointers.qnnInterface.logCreate(logCallback, logLevel, &m_logHandle)) {
      QNN_WARN("Unable to initialize logging in the backend.");
    }
  } else {
    QNN_WARN("Logging not available in the backend.");
  }
  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::initializeProfiling() {
  if (ProfilingLevel::OFF != m_profilingLevel) {
    QNN_INFO("Profiling turned on; level = %d", m_profilingLevel);
    if (ProfilingLevel::BASIC == m_profilingLevel) {
      QNN_INFO("Basic profiling requested. Creating Qnn Profile object.");
      if (QNN_PROFILE_NO_ERROR !=
          m_qnnFunctionPointers.qnnInterface.profileCreate(
              m_backendHandle, QNN_PROFILE_LEVEL_BASIC, &m_profileBackendHandle)) {
        QNN_WARN("Unable to create profile handle in the backend.");
        return StatusCode::FAILURE;
      }
    } else if (ProfilingLevel::DETAILED == m_profilingLevel) {
      QNN_INFO("Detailed profiling requested. Creating Qnn Profile object.");
      if (QNN_PROFILE_NO_ERROR !=
          m_qnnFunctionPointers.qnnInterface.profileCreate(
              m_backendHandle, QNN_PROFILE_LEVEL_DETAILED, &m_profileBackendHandle)) {
        QNN_ERROR("Unable to create profile handle in the backend.");
        return StatusCode::FAILURE;
      }
    }
  }
  return StatusCode::SUCCESS;
}

// Simple method to report error from app to lib.
int32_t qnn_app::QnnInferenceEngine::reportError(const std::string& err) {
  QNN_ERROR("%s", err.c_str());
  return EXIT_FAILURE;
}

// Initialize a QnnBackend.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::initializeBackend() {
  auto qnnStatus = m_qnnFunctionPointers.qnnInterface.backendCreate(
      m_logHandle, (const QnnBackend_Config_t**)m_backendConfig, &m_backendHandle);
  if (QNN_BACKEND_NO_ERROR != qnnStatus) {
    QNN_ERROR("Could not initialize backend due to error = %d", qnnStatus);
    return StatusCode::FAILURE;
  }
  QNN_INFO("Initialize Backend Returned Status = %d", qnnStatus);
  m_isBackendInitialized = true;
  return StatusCode::SUCCESS;
}

// Terminate the backend after done.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::terminateBackend() {
  if ((m_isBackendInitialized && nullptr != m_qnnFunctionPointers.qnnInterface.backendFree) &&
      QNN_BACKEND_NO_ERROR != m_qnnFunctionPointers.qnnInterface.backendFree(m_backendHandle)) {
    QNN_ERROR("Could not terminate backend");
    return StatusCode::FAILURE;
  }
  m_isBackendInitialized = false;
  return StatusCode::SUCCESS;
}

// Register op packages and interface providers supplied during
// object creation. If there are multiple op packages, register
// them sequentially in the order provided.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::registerOpPackages() {
  const size_t pathIdx              = 0;
  const size_t interfaceProviderIdx = 1;
  for (auto const& opPackagePath : m_opPackagePaths) {
    std::vector<std::string> opPackage;
    split(opPackage, opPackagePath, ':');
    QNN_DEBUG("opPackagePath: %s", opPackagePath.c_str());
    const char* target     = nullptr;
    const size_t targetIdx = 2;
    if (opPackage.size() != 2 && opPackage.size() != 3) {
      QNN_ERROR("Malformed opPackageString provided: %s", opPackagePath.c_str());
      return StatusCode::FAILURE;
    }
    if (opPackage.size() == 3) {
      target = (char*)opPackage[targetIdx].c_str();
    }
    if (nullptr == m_qnnFunctionPointers.qnnInterface.backendRegisterOpPackage) {
      QNN_ERROR("backendRegisterOpPackageFnHandle is nullptr.");
      return StatusCode::FAILURE;
    }
    if (QNN_BACKEND_NO_ERROR != m_qnnFunctionPointers.qnnInterface.backendRegisterOpPackage(
                                    m_backendHandle,
                                    (char*)opPackage[pathIdx].c_str(),
                                    (char*)opPackage[interfaceProviderIdx].c_str(),
                                    target)) {
      QNN_ERROR("Could not register Op Package: %s and interface provider: %s",
                opPackage[pathIdx].c_str(),
                opPackage[interfaceProviderIdx].c_str());
      return StatusCode::FAILURE;
    }
    QNN_INFO("Registered Op Package: %s and interface provider: %s",
             opPackage[pathIdx].c_str(),
             opPackage[interfaceProviderIdx].c_str());
  }
  return StatusCode::SUCCESS;
}

// Create a Context in a backend.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::createContext() {
  if (QNN_CONTEXT_NO_ERROR !=
      m_qnnFunctionPointers.qnnInterface.contextCreate(m_backendHandle,
                                                       m_deviceHandle,
                                                       (const QnnContext_Config_t**)m_contextConfig,
                                                       &m_context)) {
    QNN_ERROR("Could not create context");
    return StatusCode::FAILURE;
  }
  m_isContextCreated = true;
  return StatusCode::SUCCESS;
}

// Free context after done.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::freeContext() {
  // clear graph info first.  NOTE: shutdown() (the only current caller)
  // always runs freeGraphs() before freeContext(), which already frees
  // m_graphsInfo and sets it to nullptr — so this block is a no-op in that
  // path. Kept for safety if freeContext() is ever called independently
  // of the unified shutdown() sequence; do not remove without confirming
  // no caller still relies on it to free un-freed graph info.
  if (m_graphsInfo) {
    for (uint32_t gIdx = 0; gIdx < m_graphsCount; gIdx++) {
      if (m_graphsInfo[gIdx]) {
        if (nullptr != m_graphsInfo[gIdx]->graphName) {
          free(m_graphsInfo[gIdx]->graphName);
          m_graphsInfo[gIdx]->graphName = nullptr;
        }
        qnn_wrapper_api::freeQnnTensors(m_graphsInfo[gIdx]->inputTensors,
                                        m_graphsInfo[gIdx]->numInputTensors);
        qnn_wrapper_api::freeQnnTensors(m_graphsInfo[gIdx]->outputTensors,
                                        m_graphsInfo[gIdx]->numOutputTensors);
      }
    }
    free(*m_graphsInfo);
  }
  free(m_graphsInfo);
  m_graphsInfo = nullptr;
  m_contextConfig = nullptr;
  m_contextConfigPtrs.clear();
  m_enabledGraphCstr.clear();
  m_enabledGraphIndex.clear();

  if (QNN_CONTEXT_NO_ERROR !=
      m_qnnFunctionPointers.qnnInterface.contextFree(m_context, m_profileBackendHandle)) {
    QNN_ERROR("Could not free context");
    return StatusCode::FAILURE;
  }

  if (ProfilingLevel::OFF != m_profilingLevel) {
    extractBackendProfilingInfo(m_profileBackendHandle);
  }
  m_isContextCreated = false;
  return StatusCode::SUCCESS;
}

// Calls composeGraph function in QNN's model.so.
// composeGraphs is supposed to populate graph related
// information in m_graphsInfo and m_graphsCount.
// m_debug is the option supplied to composeGraphs to
// say that all intermediate tensors including output tensors
// are expected to be read by the app.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::composeGraphs() {
  auto returnStatus = StatusCode::SUCCESS;
  // If DLC path is provided, use DLC-based composition
  if (!m_dlcPath.empty()) {
    QNN_INFO("DLC path (%s) provided, using DLC-based graph composition\n", m_dlcPath.c_str());
    returnStatus = composeGraphsFromDlc();
    return returnStatus;
  } else{
    // Default: compose with QNN's model.so
    // Default path: use model.so
    QNN_INFO("Using model.so for graph composition");
    if (qnn_wrapper_api::ModelError_t::MODEL_NO_ERROR !=
        m_qnnFunctionPointers.composeGraphsFnHandle(
                                m_backendHandle,
                                m_qnnFunctionPointers.qnnInterface,
                                m_context,
                                (const qnn_wrapper_api::GraphConfigInfo_t**)m_graphConfigsInfo,
                                m_graphConfigsInfoCount,
                                &m_graphsInfo,
                                &m_graphsCount,
                                m_debug,
                                log::getLogCallback(),
                                log::getLogLevel())) {
      QNN_ERROR("Failed in composeGraphs()");
      returnStatus = StatusCode::FAILURE;
    }
  }
  return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::finalizeGraphs() {
  for (size_t graphIdx = 0; graphIdx < m_graphsCount; graphIdx++) {
    if (QNN_GRAPH_NO_ERROR !=
        m_qnnFunctionPointers.qnnInterface.graphFinalize(
            (*m_graphsInfo)[graphIdx].graph, m_profileBackendHandle, nullptr)) {
      return StatusCode::FAILURE;
    }
  }
  if (ProfilingLevel::OFF != m_profilingLevel) {
    extractBackendProfilingInfo(m_profileBackendHandle);
  }
  auto returnStatus = StatusCode::SUCCESS;
  if (!m_saveBinaryName.empty()) {
    QNN_INFO("Before saveBinary(): saving context and metadata.");
    returnStatus = saveBinary();
  } else {
    QNN_DEBUG("m_saveBinaryName is empty()");
  }
  return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::contextApplyBinarySection(QnnContext_SectionType_t section) {
    qnn_app::StatusCode returnStatus = qnn_app::StatusCode::SUCCESS;
      for(auto loraadapter = m_lora_adapters.begin(); loraadapter != m_lora_adapters.end(); ++loraadapter){
        std::string model_name = loraadapter->m_graph_name;  
        std::vector<std::string> bin_paths = loraadapter->m_bin_paths;  

        for (std::string binaryUpdatesPath : bin_paths){
          m_profilingOption = ProfilingOption::NONE;   
          returnStatus = applyBinarySection(
              model_name, binaryUpdatesPath, section, m_useMmap,
              m_profilingLevel, m_profilingOption);

          if (returnStatus != qnn_app::StatusCode::SUCCESS) {
              QNN_ERROR("Error during call to applyBinarySection.");
              return returnStatus;
          }
        }
    }
  
    return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::applyBinarySection(
    std::string graphName,
    std::string binaryPath,
    QnnContext_SectionType_t sectionType,
    bool useMmap,
    ProfilingLevel profilingLevel,
    ProfilingOption profilingOption) {

    QNN_FUNCTION_ENTRY_LOG;
    // Get Graph handle
    if (m_qnnFunctionPointers.qnnInterface.propertyHasCapability(QNN_PROPERTY_CONTEXT_SUPPORT_BINARY_UPDATES) !=
        QNN_PROPERTY_SUPPORTED) {
        QNN_ERROR("Backend does not support updates to context binary.");
        return qnn_app::StatusCode::FAILURE;
    }
    Qnn_GraphHandle_t graphHandle{ nullptr };
    for (size_t graphIdx = 0; graphIdx < m_graphInfoPtrList.size(); graphIdx++) {
        auto graphInfo = *(m_graphInfoPtrList[graphIdx]);
        if (strcmp(graphInfo.graphName, graphName.c_str()) == 0) {
            graphHandle = graphInfo.graph;
            break;
        }
    }
    if (graphHandle == nullptr) {
        QNN_ERROR("Unable to find the graph with name = %s", graphName.c_str());
        return qnn_app::StatusCode::FAILURE;
    }

    uint64_t bufferSize{ 0 };
    // Read serialized binary into a byte buffer
    tools::datautil::StatusCode status{ tools::datautil::StatusCode::SUCCESS };
    std::tie(status, bufferSize) = tools::datautil::getFileSize(binaryPath);
    if (0 == bufferSize) {
        QNN_ERROR("Received path to an empty file. Nothing to deserialize.");
        return StatusCode::FAILURE;
    }

    std::unique_ptr<uint8_t[]> buffer;
    uint8_t* bufferPtr;

#ifdef QNN_ENABLE_MMAP
    std::unique_ptr<mmapped::File> mmappedFile{ nullptr };
#endif

    try {
#ifdef QNN_ENABLE_MMAP
        if (!useMmap) {
#endif
            buffer = std::unique_ptr<uint8_t[]>(new uint8_t[bufferSize]);
            bufferPtr = buffer.get();

            status = tools::datautil::readBinaryFromFile(binaryPath, bufferPtr, bufferSize);
            if (status != tools::datautil::StatusCode::SUCCESS) {
                QNN_ERROR("Failed to read binary data.");
                return StatusCode::FAILURE;
            }
#ifdef QNN_ENABLE_MMAP
        }
        else {
            QNN_VERBOSE("Using mmap for loading the cached binary file at %s", binaryPath.c_str());
            mmappedFile = std::unique_ptr<mmapped::File>(new mmapped::File(binaryPath, false));
            bufferPtr = mmappedFile->data();
        }
#endif
    }
    catch (std::bad_alloc&) {
        QNN_ERROR("Failed to allocate memory.");
        return StatusCode::FAILURE;
    }

    void* voidBufferPtr = static_cast<void*>(bufferPtr);
    QnnContext_Buffer_t contextBuffer{ QNN_CONTEXT_BUFFER_VERSION_1,
                                      {QNN_CONTEXTMEMTYPE_RAW, {{voidBufferPtr, bufferSize}}} };

    // Get Profile Handle
    Qnn_ProfileHandle_t profileBackendHandle{ nullptr };
    bool isProfileHandleCreated = false;
    if (profilingLevel != ProfilingLevel::OFF && profilingLevel != ProfilingLevel::CLIENT &&
        qnn_app::StatusCode::SUCCESS == initializeProfileHandle(&m_qnnFunctionPointers.qnnInterface,
            profilingLevel,
            &profileBackendHandle,
            m_numMaxEvents)) {
        isProfileHandleCreated = true;
    }
    if (profilingOption != ProfilingOption::NONE && isProfileHandleCreated) {
        if (qnn_app::StatusCode::SUCCESS != initializeProfileConfigOption(
            &m_qnnFunctionPointers.qnnInterface, profilingOption, profileBackendHandle)) {
            QNN_ERROR("Unable to set Profiling Option: %d", profilingOption);
            return qnn_app::StatusCode::FAILURE;
        }
    }

    Qnn_ErrorHandle_t executeStatus = QNN_GRAPH_NO_ERROR;

    // Make API CALL
    // TODO: Re-enable profile + signal. For now use wall clock
    auto start = std::chrono::system_clock::now();
    executeStatus = m_qnnFunctionPointers.qnnInterface.contextApplyBinarySection(
        m_context, graphHandle, sectionType, &contextBuffer, nullptr, nullptr);

    auto end = std::chrono::system_clock::now();
    auto elapsed = end - start;
    QNN_VERBOSE("Updated binary with an approximate time %u", elapsed.count());

    if (QNN_GET_ERROR_CODE(executeStatus) != QNN_SUCCESS) {
        if (QNN_GET_ERROR_CODE(executeStatus) == QNN_CONTEXT_ERROR_UNSUPPORTED_FEATURE) {
            QNN_ERROR("Backend does not support application of binary section.");
        }
        else if (QNN_GET_ERROR_CODE(executeStatus) == QNN_CONTEXT_ERROR_MEM_ALLOC) {
            QNN_ERROR("Memory allocation error while creating context update.");
        }
        return qnn_app::StatusCode::FAILURE;
    }
    else {
        QNN_VERBOSE("Binary section retrieved from %s and applied to graph %s.\n",
            binaryPath.c_str(),
            graphName.c_str());
    }

    if (isProfileHandleCreated) {
        terminateProfileHandle(&m_qnnFunctionPointers.qnnInterface, profileBackendHandle);
    }
    QNN_FUNCTION_EXIT_LOG;
    return qnn_app::StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::initializeProfileHandle(
    const QNN_INTERFACE_VER_TYPE* qnnInterfaceHandle,
    ProfilingLevel profilingLevel,
    Qnn_ProfileHandle_t* profileHandle,
    const uint64_t numMaxEvents) {
    QNN_FUNCTION_ENTRY_LOG;
    if (nullptr == qnnInterfaceHandle->profileCreate) {
        if (ProfilingLevel::CLIENT != profilingLevel) {
            QNN_ERROR(
                "Profiling not supported by this backend. Cannot capture basic profiling "
                "information from backend. Only net run captured stats are present.");
            return StatusCode::FAILURE;
        }
        else {
            return StatusCode::SUCCESS;
        }
    }

    if (ProfilingLevel::BASIC == profilingLevel) {
        auto qnnStatus =
            qnnInterfaceHandle->profileCreate(m_backendHandle, QNN_PROFILE_LEVEL_BASIC, profileHandle);
        if (QNN_PROFILE_NO_ERROR != qnnStatus) {
            QNN_ERROR(
                "Unable to create Basic profile handle in the backend.");
            return verifyFailReturnStatus(qnnStatus);
        }
    }
    else {
        auto qnnStatus = qnnInterfaceHandle->profileCreate(
            m_backendHandle, QNN_PROFILE_LEVEL_DETAILED, profileHandle);
        if (QNN_PROFILE_NO_ERROR != qnnStatus) {
            QNN_ERROR(
                "Unable to create Detailed profile handle in the backend.");
            return verifyFailReturnStatus(qnnStatus);
        }
    }

    if (numMaxEvents != std::numeric_limits<uint64_t>::max()) {
        if (qnnInterfaceHandle->propertyHasCapability(QNN_PROPERTY_PROFILE_SUPPORT_MAX_EVENTS_CONFIG) ==
            QNN_PROPERTY_SUPPORTED) {
            QnnProfile_Config_t numMaxEventsConfig = QNN_PROFILE_CONFIG_INIT;
            numMaxEventsConfig.option = QNN_PROFILE_CONFIG_OPTION_MAX_EVENTS;
            numMaxEventsConfig.numMaxEvents = numMaxEvents;
            const QnnProfile_Config_t* profileConfigs[] = { &numMaxEventsConfig, nullptr };
            Qnn_ErrorHandle_t qnnProfileError =
                qnnInterfaceHandle->profileSetConfig(*profileHandle, profileConfigs);
            if (qnnProfileError != QNN_PROFILE_NO_ERROR) {
                QNN_ERROR(
                    "Failed to set profile config option: %d, with error: %d",
                    numMaxEventsConfig.option,
                    qnnProfileError);
                return StatusCode::FAILURE;
            }
        }
        else {
            QNN_ERROR("Unsupported profile config supplied: set number of max profiling events.");
            return StatusCode::FAILURE;
        }
    }

    QNN_FUNCTION_EXIT_LOG;
    return StatusCode::SUCCESS;
}

bool qnn_app::QnnInferenceEngine::binaryUpdates() {
    return m_lora_adapters.size() > 0;
}

void qnn_app::QnnInferenceEngine::update_m_lora_adapters(std::vector<LoraAdapter>& lora_adapters) {
    m_lora_adapters = lora_adapters;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::initializeProfileConfigOption(
    const QNN_INTERFACE_VER_TYPE* qnnInterfaceHandle,
    ProfilingOption profilingOption,
    Qnn_ProfileHandle_t profileHandle) {
    QNN_FUNCTION_ENTRY_LOG;
    qnn_app::StatusCode returnStatus = qnn_app::StatusCode::FAILURE;
    QnnProfile_Config_t optraceConfig = QNN_PROFILE_CONFIG_INIT;
    if (profilingOption == qnn_app::ProfilingOption::OPTRACE) {
        optraceConfig.option = QNN_PROFILE_CONFIG_OPTION_ENABLE_OPTRACE;
        optraceConfig.enableOptrace = true;
        const QnnProfile_Config_t* profileConfigs[] = { &optraceConfig, nullptr };
        Qnn_ErrorHandle_t qnnStatus =
            qnnInterfaceHandle->profileSetConfig(profileHandle, profileConfigs);
        if (QNN_PROFILE_NO_ERROR != qnnStatus) {
            QNN_ERROR(
                "Failed to set profile config option: %d, with error: %d",
                profilingOption,
                qnnStatus);
        }
        returnStatus = verifyFailReturnStatus(qnnStatus);

    }
    else {
        QNN_ERROR("Unknown config option: %d", profilingOption);
        returnStatus = qnn_app::StatusCode::FAILURE;
    }

    QNN_FUNCTION_EXIT_LOG;
    return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::terminateProfileHandle(
    const QNN_INTERFACE_VER_TYPE* qnnInterfaceHandle, Qnn_ProfileHandle_t profileHandle) {
    QNN_FUNCTION_ENTRY_LOG;
    auto returnStatus = qnn_app::StatusCode::SUCCESS;
    if (nullptr != profileHandle && nullptr != qnnInterfaceHandle->profileFree) {
        QNN_DEBUG("Freeing backend profile object.");
        auto result = qnnInterfaceHandle->profileFree(profileHandle);
        if (QNN_PROFILE_NO_ERROR != result) {
            QNN_ERROR("Could not free backend profile handle.");
        }
        returnStatus = verifyFailReturnStatus(result);
    }
    QNN_FUNCTION_EXIT_LOG;
    return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::addGraphToContext(
    qnn_wrapper_api::GraphInfo_t* graphInfo) {
    QNN_FUNCTION_ENTRY_LOG;
    m_graphInfoPtrList.push_back(graphInfo);
    QNN_FUNCTION_EXIT_LOG;
    return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::addGraphsToContext(
    qnn_wrapper_api::GraphInfo_t** graphInfos, uint32_t numGraphs) {
    QNN_FUNCTION_ENTRY_LOG;
    for (uint32_t i = 0; i < numGraphs; i++) {
        m_graphInfoPtrList.push_back(graphInfos[i]);
    }
    QNN_FUNCTION_EXIT_LOG;
    return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::createFromBinary() {
  QNN_FUNCTION_ENTRY_LOG;
  if (m_cachedBinaryPath.empty()) {
    QNN_ERROR("No name provided to read binary file from.");
    return StatusCode::FAILURE;
  }
  if (nullptr == m_qnnFunctionPointers.qnnSystemInterface.systemContextCreate ||
      nullptr == m_qnnFunctionPointers.qnnSystemInterface.systemContextGetBinaryInfo ||
      nullptr == m_qnnFunctionPointers.qnnSystemInterface.systemContextFree) {
    QNN_ERROR("QNN System function pointers are not populated.");
    return StatusCode::FAILURE;
  }
  uint64_t bufferSize{0};

  // TimerHelper timerHelper;

  tools::datautil::StatusCode status{tools::datautil::StatusCode::SUCCESS};
  std::tie(status, bufferSize) = tools::datautil::getFileSize(m_cachedBinaryPath);
  if (0 == bufferSize) {
    QNN_ERROR("Received path to an empty file. Nothing to deserialize.");
    return StatusCode::FAILURE;
  }

#ifdef _WIN32
#define MMAP_FILE
#endif

#ifdef MMAP_FILE
  HANDLE hFile = CreateFile(m_cachedBinaryPath.c_str(), GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
  if (hFile == INVALID_HANDLE_VALUE) {
    printf("Failed to open file %s. err: %s", m_cachedBinaryPath.c_str(), strerror(errno));
    return StatusCode::FAILURE;
  }

  // Ensure bufferSize matches the real file size seen by WinAPI (important for >4GB).
  LARGE_INTEGER liSize{};
  if (!GetFileSizeEx(hFile, &liSize) || liSize.QuadPart <= 0) {
	printf("GetFileSizeEx failed. err: %s", strerror(errno));
    CloseHandle(hFile);
    return StatusCode::FAILURE;
  }
  bufferSize = static_cast<uint64_t>(liSize.QuadPart);

  // Ensure handles are closed on all paths.
  HANDLE hFileMap = NULL;
  uint8_t *buffer  = NULL;
  auto cleanupWinMmap = [&]() {
    if (buffer) {
      UnmapViewOfFile(buffer);
      buffer = NULL;
    }
    if (hFileMap) {
      CloseHandle(hFileMap);
      hFileMap = NULL;
    }
    if (hFile != INVALID_HANDLE_VALUE) {
      CloseHandle(hFile);
      hFile = INVALID_HANDLE_VALUE;
    }
  };

  // CreateFileMapping size is 64-bit via (dwMaximumSizeHigh, dwMaximumSizeLow).
  DWORD sizeLow  = static_cast<DWORD>(bufferSize & 0xFFFFFFFFull);
  DWORD sizeHigh = static_cast<DWORD>((bufferSize >> 32) & 0xFFFFFFFFull);
  hFileMap = CreateFileMapping(hFile, NULL, PAGE_READONLY, sizeHigh, sizeLow, NULL);

  if (hFileMap == NULL) {
    printf("Failed to create file mapping of file %s. err: %s", m_cachedBinaryPath.c_str(), strerror(errno));
    cleanupWinMmap();
    return StatusCode::FAILURE;
  }

  // MapViewOfFile with dwNumberOfBytesToMap=0 maps the entire mapping object.
  buffer = (uint8_t *)MapViewOfFile(hFileMap, FILE_MAP_READ, 0, 0, 0);

  if (buffer == NULL) {
    printf("MapViewOfFile fail %s. err: %s", m_cachedBinaryPath.c_str(), strerror(errno));
    cleanupWinMmap();
    return StatusCode::FAILURE;
  }
#else
  std::shared_ptr<uint8_t> buffer{nullptr};
  // read serialized binary into a byte buffer

  buffer = std::shared_ptr<uint8_t>(new uint8_t[bufferSize], std::default_delete<uint8_t[]>());
  if (!buffer) {
    QNN_ERROR("Failed to allocate memory.");
    return StatusCode::FAILURE;
  }

  status = tools::datautil::readBinaryFromFile(
      m_cachedBinaryPath, reinterpret_cast<uint8_t*>(buffer.get()), bufferSize);
  if (status != tools::datautil::StatusCode::SUCCESS) {
    QNN_ERROR("Failed to read binary data.");
    return StatusCode::FAILURE;
  }
#endif

  // timerHelper.Print("Read model file to memory.");
  // timerHelper.Reset();

  // inspect binary info
  auto returnStatus = StatusCode::SUCCESS;
  QnnSystemContext_Handle_t sysCtxHandle{nullptr};
  if (QNN_SUCCESS != m_qnnFunctionPointers.qnnSystemInterface.systemContextCreate(&sysCtxHandle)) {
    QNN_ERROR("Could not create system handle.");
    returnStatus = StatusCode::FAILURE;
  }
  const QnnSystemContext_BinaryInfo_t* binaryInfo{nullptr};
  Qnn_ContextBinarySize_t binaryInfoSize{0};
  if (StatusCode::SUCCESS == returnStatus &&
      QNN_SUCCESS != m_qnnFunctionPointers.qnnSystemInterface.systemContextGetBinaryInfo(
                         sysCtxHandle,
#ifdef MMAP_FILE
                         static_cast<void*>(buffer),
#else
                         static_cast<void*>(buffer.get()),
#endif
                         bufferSize,
                         &binaryInfo,
                         &binaryInfoSize)) {
    QNN_ERROR("Failed to get context binary info");
    returnStatus = StatusCode::FAILURE;
  }

  // fill GraphInfo_t based on binary info
  if (StatusCode::SUCCESS == returnStatus &&
      !copyMetadataToGraphsInfo(binaryInfo, m_graphsInfo, m_graphsCount)) {
    QNN_ERROR("Failed to copy metadata.");
    returnStatus = StatusCode::FAILURE;
  }
  m_qnnFunctionPointers.qnnSystemInterface.systemContextFree(sysCtxHandle);
  sysCtxHandle = nullptr;

  if (StatusCode::SUCCESS != addGraphsToContext(m_graphsInfo, m_graphsCount)) {
      QNN_ERROR("Unable to add the retrieved Graphs into ContextWrapper");
      returnStatus = StatusCode::FAILURE;
  }

  if (StatusCode::SUCCESS == returnStatus &&
      StatusCode::SUCCESS != setupContextConfigs()) {
    QNN_ERROR("Failed to set up context configs.");
    returnStatus = StatusCode::FAILURE;
  }

  if (StatusCode::SUCCESS == returnStatus &&
      nullptr == m_qnnFunctionPointers.qnnInterface.contextCreateFromBinary) {
    QNN_ERROR("contextCreateFromBinaryFnHandle is nullptr.");
    returnStatus = StatusCode::FAILURE;
  }
  if (StatusCode::SUCCESS == returnStatus &&
      m_qnnFunctionPointers.qnnInterface.contextCreateFromBinary(
          m_backendHandle,
          m_deviceHandle,
          (const QnnContext_Config_t**)m_contextConfig,
#ifdef MMAP_FILE
          static_cast<void*>(buffer),
#else
          static_cast<void*>(buffer.get()),
#endif
          bufferSize,
          &m_context,
          m_profileBackendHandle)) {
    QNN_ERROR("Could not create context from binary.");
    returnStatus = StatusCode::FAILURE;
  }
  if (ProfilingLevel::OFF != m_profilingLevel) {
    extractBackendProfilingInfo(m_profileBackendHandle);
  }
  m_isContextCreated = true;
  if (StatusCode::SUCCESS == returnStatus) {
    for (size_t graphIdx = 0; graphIdx < m_graphsCount; graphIdx++) {
      if (nullptr == m_qnnFunctionPointers.qnnInterface.graphRetrieve) {
        QNN_ERROR("graphRetrieveFnHandle is nullptr.");
        returnStatus = StatusCode::FAILURE;
        break;
      }
      if (QNN_SUCCESS !=
          m_qnnFunctionPointers.qnnInterface.graphRetrieve(
              m_context, (*m_graphsInfo)[graphIdx].graphName, &((*m_graphsInfo)[graphIdx].graph))) {
        QNN_ERROR("Unable to retrieve graph handle for graph Idx: %d", graphIdx);
        returnStatus = StatusCode::FAILURE;
      }
    }
  }
  if (StatusCode::SUCCESS != returnStatus) {
    QNN_DEBUG("Cleaning up graph Info structures.");
    qnn_wrapper_api::freeGraphsInfo(&m_graphsInfo, m_graphsCount);
  }

  // timerHelper.Print("contextCreateFromBinary.");
  // timerHelper.Reset();

#ifdef MMAP_FILE
  cleanupWinMmap();
#endif

  // timerHelper.Print("UnmapViewOfFile.");

QNN_FUNCTION_EXIT_LOG;
  return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::saveBinary() {
  if (m_saveBinaryName.empty()) {
    QNN_ERROR("No name provided to save binary file.");
    return StatusCode::FAILURE;
  }
  if (nullptr == m_qnnFunctionPointers.qnnInterface.contextGetBinarySize ||
      nullptr == m_qnnFunctionPointers.qnnInterface.contextGetBinary) {
    QNN_ERROR("contextGetBinarySizeFnHandle or contextGetBinaryFnHandle is nullptr.");
    return StatusCode::FAILURE;
  }
  uint64_t requiredBufferSize{0};
  if (QNN_CONTEXT_NO_ERROR !=
      m_qnnFunctionPointers.qnnInterface.contextGetBinarySize(m_context, &requiredBufferSize)) {
    QNN_ERROR("Could not get the required binary size.");
    return StatusCode::FAILURE;
  }
  std::unique_ptr<uint8_t[]> saveBuffer(new uint8_t[requiredBufferSize]);
  if (nullptr == saveBuffer) {
    QNN_ERROR("Could not allocate buffer to save binary.");
    return StatusCode::FAILURE;
  }
  uint64_t writtenBufferSize{0};
  if (QNN_CONTEXT_NO_ERROR !=
      m_qnnFunctionPointers.qnnInterface.contextGetBinary(m_context,
                                                          reinterpret_cast<void*>(saveBuffer.get()),
                                                          requiredBufferSize,
                                                          &writtenBufferSize)) {
    QNN_ERROR("Could not get binary.");
    return StatusCode::FAILURE;
  }
  if (requiredBufferSize < writtenBufferSize) {
    QNN_ERROR(
        "Illegal written buffer size [%d] bytes. Cannot exceed allocated memory of [%d] bytes",
        writtenBufferSize,
        requiredBufferSize);
    return StatusCode::FAILURE;
  }
#ifndef __hexagon__
  //printf("save to .dlc.bin? m_isGpu=%d,m_runInCpu=%d\n", m_isGpu, m_runInCpu);
  if(!m_isGpu && !m_runInCpu){
    auto dataUtilStatus = tools::datautil::writeBinaryToFile(
        m_outputPath, m_saveBinaryName + ".bin", (uint8_t*)saveBuffer.get(), writtenBufferSize);
    if (tools::datautil::StatusCode::SUCCESS != dataUtilStatus) {
      QNN_ERROR("Error while writing binary to file.");
      return StatusCode::FAILURE;
    }
  }
#endif
  return StatusCode::SUCCESS;
}

// C:\Qualcomm\AIStack\QNN\<version>\include\QNN\QnnProfile.h
// C:\Qualcomm\AIStack\QNN\<version>\include\QNN\HTP\QnnHtpProfile.h
qnn_app::StatusCode qnn_app::QnnInferenceEngine::composeGraphsFromDlc() {
  QNN_DEBUG("Composing graphs from DLC\n");
  // Create DLC handle using utility function
  auto dlcStatus = dlc_utils::createDlcHandle(m_qnnFunctionPointers.qnnSystemInterfaceHandle,
                                              m_dlcPath,
                                              log::getLogCallback(),
                                              log::getLogLevel(),
                                              m_dlcLogHandle,
                                              m_dlcHandle);

  if (dlc_utils::StatusCode::SUCCESS != dlcStatus) {
    QNN_ERROR("Failed to create DLC handle");
    return StatusCode::FAILURE;
  }

  // Compose graphs from DLC using utility function
  dlcStatus = dlc_utils::composeGraphsFromDlc(m_qnnFunctionPointers.qnnSystemInterfaceHandle,
                                              m_dlcHandle,
                                              m_backendHandle,
                                              m_context,
                                              m_qnnFunctionPointers.qnnInterfaceHandle,
                                              m_graphsInfo,
                                              m_graphsCount);

  if (dlc_utils::StatusCode::SUCCESS != dlcStatus) {
    QNN_ERROR("Failed to compose graphs from DLC");
    return StatusCode::FAILURE;
  }

  QNN_INFO("Successfully composed %d graphs from DLC", m_graphsCount);
  return StatusCode::SUCCESS;
}
qnn_app::StatusCode qnn_app::QnnInferenceEngine::extractBackendProfilingInfo(
    Qnn_ProfileHandle_t profileHandle) {
  if (nullptr == profileHandle) {
    QNN_ERROR("Backend Profile handle is nullptr; may not be initialized.");
    return StatusCode::FAILURE;
  }
  const QnnProfile_EventId_t* profileEvents{nullptr};
  uint32_t numEvents{0};
  if (QNN_PROFILE_NO_ERROR != m_qnnFunctionPointers.qnnInterface.profileGetEvents(
                                  profileHandle, &profileEvents, &numEvents)) {
    QNN_ERROR("Failure in profile get events.");
    return StatusCode::FAILURE;
  }
  QNN_INFO("ProfileEvents: [%p], numEvents: [%d]", profileEvents, numEvents);
  for (size_t event = 0; event < numEvents; event++) {
    extractProfilingEvent(*(profileEvents + event));
    extractProfilingSubEvents(*(profileEvents + event));
  }
  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::extractProfilingSubEvents(
    QnnProfile_EventId_t profileEventId) {
  const QnnProfile_EventId_t* profileSubEvents{nullptr};
  uint32_t numSubEvents{0};
  if (QNN_PROFILE_NO_ERROR != m_qnnFunctionPointers.qnnInterface.profileGetSubEvents(
                                  profileEventId, &profileSubEvents, &numSubEvents)) {
    QNN_ERROR("Failure in profile get sub events.");
    return StatusCode::FAILURE;
  }
  QNN_INFO("ProfileSubEvents: [%p], numSubEvents: [%d]", profileSubEvents, numSubEvents);
  for (size_t subEvent = 0; subEvent < numSubEvents; subEvent++) {
    extractProfilingEvent(*(profileSubEvents + subEvent));
    extractProfilingSubEvents(*(profileSubEvents + subEvent));
  }
  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::extractProfilingEvent(
    QnnProfile_EventId_t profileEventId) {
  QnnProfile_EventData_t eventData;
  if (QNN_PROFILE_NO_ERROR !=
      m_qnnFunctionPointers.qnnInterface.profileGetEventData(profileEventId, &eventData)) {
    QNN_WARN("Failure in profile get event type.");
    return StatusCode::FAILURE;
  }
  QNN_INFO("Printing Event Info - Event Type: [%d], Event Value: [%" PRIu64
            "], Event Identifier: [%s], Event Unit: [%d]",
            eventData.type,
            eventData.value,
            eventData.identifier,
            eventData.unit);
  return StatusCode::SUCCESS;
}

namespace {

// Event types of the HTP backend (QnnHtpProfile.h); the numbers are part of the QNN API and are the
// same in every SDK that has them, so they are defined here instead of including that header.
constexpr uint32_t kHtpEventHostRpcUs         = 3001;  // QNN_HTP_PROFILE_EVENTTYPE_GRAPH_EXECUTE_HOST_RPC_TIME_MICROSEC
constexpr uint32_t kHtpEventHtpRpcUs          = 3002;  // ..._GRAPH_EXECUTE_HTP_RPC_TIME_MICROSEC
constexpr uint32_t kHtpEventAccelCycles       = 3003;  // ..._GRAPH_EXECUTE_ACCEL_TIME_CYCLE
constexpr uint32_t kHtpEventAccelUs           = 3004;  // ..._GRAPH_EXECUTE_ACCEL_TIME_MICROSEC
constexpr uint32_t kHtpEventAccelExclWaitUs   = 3012;  // ..._GRAPH_EXECUTE_ACCEL_EXCL_WAIT_TIME_MICROSEC

// Bounds of the event walk: real graphs have a handful of levels; the cap only protects against a
// malformed (cyclic or huge) tree.
constexpr int    kMaxProfileDepth  = 16;
constexpr size_t kMaxProfileEvents = 200000;

// Visits the events of a profile handle level by level: all top-level events, then all their
// sub-events, and so on. 'visit(eventId, eventData)' returns true to stop the walk; the function
// returns true when the visitor stopped it. Per-node events (QNN_PROFILE_EVENTTYPE_NODE) are visited
// but not descended into: DETAILED profiles can hold thousands of them and none of the timing events
// we look for lives below one.
template <typename Visitor>
bool walkProfileEvents(const QNN_INTERFACE_VER_TYPE& qnn, Qnn_ProfileHandle_t handle, Visitor visit) {
  if (nullptr == handle) return false;
  const QnnProfile_EventId_t* events{nullptr};
  uint32_t numEvents{0};
  if (QNN_PROFILE_NO_ERROR != qnn.profileGetEvents(handle, &events, &numEvents) || nullptr == events) {
    return false;
  }
  std::vector<QnnProfile_EventId_t> level(events, events + numEvents);
  size_t visited = 0;
  for (int depth = 0; depth < kMaxProfileDepth && !level.empty(); depth++) {
    std::vector<QnnProfile_EventId_t> next;
    for (QnnProfile_EventId_t id : level) {
      if (++visited > kMaxProfileEvents) return false;
      QnnProfile_EventData_t data = QNN_PROFILE_EVENT_DATA_INIT;
      if (QNN_PROFILE_NO_ERROR != qnn.profileGetEventData(id, &data)) continue;
      if (visit(id, data)) return true;
      if (data.type == QNN_PROFILE_EVENTTYPE_NODE) continue;
      const QnnProfile_EventId_t* subEvents{nullptr};
      uint32_t numSubEvents{0};
      if (QNN_PROFILE_NO_ERROR == qnn.profileGetSubEvents(id, &subEvents, &numSubEvents) && subEvents) {
        next.insert(next.end(), subEvents, subEvents + numSubEvents);
      }
    }
    level.swap(next);
  }
  return false;
}

}  // namespace

uint64_t qnn_app::QnnInferenceEngine::getProfilingEvent(uint32_t eventType) {
  if (nullptr == m_profileBackendHandle) {
    return 0;  // profiling is off: no handle, no events
  }
  uint64_t value = 0;
  walkProfileEvents(m_qnnFunctionPointers.qnnInterface, m_profileBackendHandle,
                    [&](QnnProfile_EventId_t, const QnnProfile_EventData_t& data) {
                      if (data.type == eventType) {
                        value = data.value;
                        return true;
                      }
                      return false;
                    });
  return value;
}

void qnn_app::QnnInferenceEngine::readProfileSample(QnnProfileSample& sample) {
  if (nullptr == m_profileBackendHandle || ProfilingLevel::OFF == m_profilingLevel) {
    return;
  }
  const auto t0 = qai_timing::Clock::now();
  QnnProfileSample s;
  s.valid = true;
  // One bit per field of QnnProfileSample. A backend reports the same events for every execution of a
  // model, so once a complete walk has shown which of them it reports ('expected'), a later walk stops
  // as soon as it has found those: with DETAILED profiling that skips the per-node events.
  enum : uint32_t {
    kBitExecute = 1u << 0, kBitQueueWait = 1u << 1, kBitPreprocess = 1u << 2, kBitDevice = 1u << 3,
    kBitPostprocess = 1u << 4, kBitHostRpc = 1u << 5, kBitRpc = 1u << 6, kBitAccel = 1u << 7,
    kBitAccelExclWait = 1u << 8, kBitAccelCycles = 1u << 9
  };
  const uint32_t expected = m_profileEventsReported;  // 0: not known yet, walk the whole tree
  uint32_t found = 0;
  // First event of each type wins; a type reported with the wrong unit is ignored rather than
  // mislabeled (the generic QNN events must be microseconds; the HTP ones are typed by their ID).
  auto setUs = [&found](int64_t& dst, uint32_t bit, const QnnProfile_EventData_t& d, bool requireMicroUnit) {
    if (dst >= 0) return;
    if (requireMicroUnit && d.unit != QNN_PROFILE_EVENTUNIT_MICROSEC) return;
    if (d.unit == QNN_PROFILE_EVENTUNIT_CYCLES) return;
    dst = static_cast<int64_t>(d.value);
    found |= bit;
  };
  const bool stoppedEarly = walkProfileEvents(
      m_qnnFunctionPointers.qnnInterface, m_profileBackendHandle,
      [&](QnnProfile_EventId_t, const QnnProfile_EventData_t& d) {
        switch (d.type) {
          case QNN_PROFILE_EVENTTYPE_EXECUTE:             setUs(s.execute_us, kBitExecute, d, true); break;
          case QNN_PROFILE_EVENTTYPE_EXECUTE_QUEUE_WAIT:  setUs(s.queue_wait_us, kBitQueueWait, d, true); break;
          case QNN_PROFILE_EVENTTYPE_EXECUTE_PREPROCESS:  setUs(s.preprocess_us, kBitPreprocess, d, true); break;
          case QNN_PROFILE_EVENTTYPE_EXECUTE_DEVICE:      setUs(s.device_us, kBitDevice, d, true); break;
          case QNN_PROFILE_EVENTTYPE_EXECUTE_POSTPROCESS: setUs(s.postprocess_us, kBitPostprocess, d, true); break;
          case kHtpEventHostRpcUs:       setUs(s.htp_host_rpc_us, kBitHostRpc, d, false); break;
          case kHtpEventHtpRpcUs:        setUs(s.htp_rpc_us, kBitRpc, d, false); break;
          case kHtpEventAccelUs:         setUs(s.htp_accel_us, kBitAccel, d, false); break;
          case kHtpEventAccelExclWaitUs: setUs(s.htp_accel_excl_wait_us, kBitAccelExclWait, d, false); break;
          case kHtpEventAccelCycles:
            if (s.htp_accel_cycles < 0) {
              s.htp_accel_cycles = static_cast<int64_t>(d.value);
              found |= kBitAccelCycles;
            }
            break;
          default: break;
        }
        // The events are at different levels, so without 'expected' the whole tree is walked.
        return expected != 0 && (found & expected) == expected;
      });
  // A walk to the end shows what the backend reports now (also when that changed, or is nothing).
  if (!stoppedEarly) m_profileEventsReported = found;
  s.read_us = qai_timing::elapsedUs(t0, qai_timing::Clock::now());
  sample = s;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::setupContextConfigs() {
  m_contextConfig = nullptr;
  m_enabledGraphIndex.clear();
  m_enabledGraphCstr.clear();
  m_contextConfigPtrs.clear();

  // enable all graphs
  if (m_enabledGraphs.empty()) {
    return StatusCode::SUCCESS;
  }
  // Set up enabled graphs config.
  if (m_qnnFunctionPointers.qnnInterface.propertyHasCapability(
          QNN_PROPERTY_CONTEXT_SUPPORT_CONFIG_ENABLE_GRAPHS) != QNN_PROPERTY_SUPPORTED) {
    QNN_WARN("Backend does not support graph selection, Disabling this feature");
    m_enabledGraphs.clear();
    return StatusCode::SUCCESS;
  }


  // Keep track of which indices are enabled. (-1 means not enabled)
  // Set enabled graphs to the corresponding index in the enabled graph arg so we know the
  // corresponding input list.
  m_enabledGraphIndex = std::vector<int>(m_graphsCount, -1);
  m_enabledGraphCstr  = std::vector<const char*>(m_enabledGraphs.size() + 1, nullptr);
  for (size_t enabledIter = 0; enabledIter < m_enabledGraphs.size(); ++enabledIter) {
    // Check to make sure that the graph exists in the context.
    bool found = false;
    for (size_t graphNameIter = 0; graphNameIter < m_graphsCount; ++graphNameIter) {
      if (nullptr != (*m_graphsInfo)[graphNameIter].graphName &&
          m_enabledGraphs[enabledIter] == (*m_graphsInfo)[graphNameIter].graphName) {
        m_enabledGraphCstr[enabledIter]    = (*m_graphsInfo)[graphNameIter].graphName;
        m_enabledGraphIndex[graphNameIter] = enabledIter;
        found                              = true;
        break;
      }
    }
    if (!found) {
      QNN_ERROR("Enabled graph %s not found in context", m_enabledGraphs[enabledIter].c_str());
      return StatusCode::FAILURE;
    }
  }
  m_enabledGraphsCfg.option       = QnnContext_ConfigOption_t::QNN_CONTEXT_CONFIG_ENABLE_GRAPHS;
  m_enabledGraphsCfg.enableGraphs = m_enabledGraphCstr.data();
  m_contextConfigPtrs.push_back(&m_enabledGraphsCfg);
  m_contextConfigPtrs.push_back(nullptr);   // QNN expects a null-terminated array
  m_contextConfig = m_contextConfigPtrs.data();

  QNN_INFO("Creating %d of %d graphs", (int)m_enabledGraphs.size(), (int)m_graphsCount);

  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::verifyFailReturnStatus(Qnn_ErrorHandle_t errCode) {
  auto returnStatus = qnn_app::StatusCode::FAILURE;
  switch (errCode) {
    case QNN_COMMON_ERROR_SYSTEM_COMMUNICATION:
      returnStatus = qnn_app::StatusCode::FAILURE_SYSTEM_COMMUNICATION_ERROR;
      break;
    case QNN_COMMON_ERROR_SYSTEM:
      returnStatus = qnn_app::StatusCode::FAILURE_SYSTEM_ERROR;
      break;
    case QNN_COMMON_ERROR_NOT_SUPPORTED:
      returnStatus = qnn_app::StatusCode::QNN_FEATURE_UNSUPPORTED;
      break;
    default:
      break;
  }
  return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::isDevicePropertySupported() {
  if (nullptr != m_qnnFunctionPointers.qnnInterface.propertyHasCapability) {
    auto qnnStatus =
        m_qnnFunctionPointers.qnnInterface.propertyHasCapability(QNN_PROPERTY_GROUP_DEVICE);
    if (QNN_PROPERTY_NOT_SUPPORTED == qnnStatus) {
      QNN_WARN("Device property is not supported");
    }
    if (QNN_PROPERTY_ERROR_UNKNOWN_KEY == qnnStatus) {
      QNN_ERROR("Device property is not known to backend");
      return StatusCode::FAILURE;
    }
  }
  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::isFinalizeDeserializedGraphSupported() {
  auto returnStatus = StatusCode::FAILURE;
  if (nullptr != m_qnnFunctionPointers.qnnInterface.propertyHasCapability) {
    auto qnnStatus = m_qnnFunctionPointers.qnnInterface.propertyHasCapability(
        QNN_PROPERTY_GRAPH_SUPPORT_FINALIZE_DESERIALIZED_GRAPH);
    if (QNN_PROPERTY_SUPPORTED != qnnStatus) {
      QNN_ERROR("Device property is not supported");
      return returnStatus;
    }
    returnStatus = StatusCode::SUCCESS;
  }
  return returnStatus;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::getDevicePlatformInfo(
    const QnnDevice_PlatformInfo_t*& platformInfoPtr) {
  if (nullptr != m_qnnFunctionPointers.qnnInterface.deviceGetPlatformInfo) {
    auto qnnStatus =
        m_qnnFunctionPointers.qnnInterface.deviceGetPlatformInfo(m_logHandle, &platformInfoPtr);
    if (QNN_SUCCESS != qnnStatus) {
      QNN_ERROR("Failed to get device platform info");
      return StatusCode::FAILURE;
    }
  }
  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::setupDeviceConfig(
    QnnDevice_Config_t* devConfigPtr, MultiCoreDeviceConfig_t* multicoreConfigPtr) {
  const QnnDevice_PlatformInfo_t* devPlatformInfoPtr{nullptr};
  // get Device Platform info
  auto returnStatus = getDevicePlatformInfo(devPlatformInfoPtr);
  if (StatusCode::SUCCESS == returnStatus) {
    // get HW supported capabilites from Device Platform info
    const uint32_t hwNumDevices                        = devPlatformInfoPtr->v1.numHwDevices;
    QnnDevice_HardwareDeviceInfo_t* const hwDeviceInfo = devPlatformInfoPtr->v1.hwDevices;
    const uint32_t socNumCores                         = hwDeviceInfo->v1.numCores;
    QNN_INFO("qnn_app::QnnInferenceEngine::setupDeviceConfig, hwNumDevices: %d, socNumCores: %d\n", hwNumDevices, socNumCores);
  
    if (multicoreConfigPtr->coreIdVec.size() == 0) {
      // fill default coreIdVec with default [0]
      multicoreConfigPtr->coreIdVec.push_back(0);
    }
    // get number of cores specified by the user from multicoreDeviceConfig:coreIds vector
    const uint32_t devNumCores = multicoreConfigPtr->coreIdVec.size();
    const uint32_t deviceID    = multicoreConfigPtr->deviceId;
    QNN_INFO("setupDeviceConfig,deviceID=%d,deviceType=%d\n", deviceID, hwDeviceInfo->v1.deviceType);
    // check user requested 'deviceID' & 'numCores' are within bounds
    if ((hwNumDevices > deviceID) && (socNumCores >= devNumCores)) {
      QNN_INFO("Init Device Config for deviceID: %d, numCores: %d", deviceID, devNumCores);
      // populate custom:coreInfo for 'numCores'
      auto custCoreInfo = std::unique_ptr<QnnDevice_CoreInfo_t[]>(new QnnDevice_CoreInfo_t[devNumCores]);
      for (uint32_t j = 0; j < devNumCores; ++j) {
        custCoreInfo[j]             = QNN_DEVICE_CORE_INFO_INIT;
        custCoreInfo[j].v1.coreId   = multicoreConfigPtr->coreIdVec[j];
        custCoreInfo[j].v1.coreType = multicoreConfigPtr->coreType;
      }
      // populate custom:HwDeviceInfo based on above CoreInfo for 'numCores'
      QnnDevice_HardwareDeviceInfo_t custDeviceInfo = QNN_DEVICE_HARDWARE_DEVICE_INFO_INIT;
      custDeviceInfo.v1.deviceId   = devPlatformInfoPtr->v1.hwDevices[deviceID].v1.deviceId;
      custDeviceInfo.v1.deviceType = devPlatformInfoPtr->v1.hwDevices[deviceID].v1.deviceType;
      custDeviceInfo.v1.numCores   = devNumCores;
      custDeviceInfo.v1.cores      = (QnnDevice_CoreInfo_t*) custCoreInfo.get();
      // populate custom:platformInfo based on above DeviceInfo for numHwDevices = 1
      QnnDevice_PlatformInfo_t custPlatformInfo = QNN_DEVICE_PLATFORM_INFO_INIT;
      custPlatformInfo.v1.numHwDevices          = 1;
      custPlatformInfo.v1.hwDevices             = (QnnDevice_HardwareDeviceInfo_t*)&custDeviceInfo;

      uint32_t totalPtmInfoSize = sizeof(QnnDevice_PlatformInfo_t);
      // get custom:platform info size based on user requested 'numCores'
      totalPtmInfoSize += sizeof(QnnDevice_HardwareDeviceInfo_t) +
                          sizeof(QnnDevice_DeviceInfoExtension_t) +
                          (devNumCores * sizeof(QnnDevice_CoreInfo_t));
      // mem alloc for custom:platform info
      QnnDevice_PlatformInfo_t* const custPlatformInfoPtr =
          static_cast<QnnDevice_PlatformInfo_t*>(calloc(1, totalPtmInfoSize));
      // init custom:platform info mem
      if (custPlatformInfoPtr) {
        // mem-copy 'platformInfo' to custom:platform info
        std::memcpy(custPlatformInfoPtr, &custPlatformInfo, sizeof(QnnDevice_PlatformInfo_t));

        // re-init custom:platform.hwDevices ptr as above memcpy will overwrite malloc'ed ptr
        // address
        custPlatformInfoPtr->v1.hwDevices =
            (QnnDevice_HardwareDeviceInfo_t*)((uint8_t*)(custPlatformInfoPtr) +
                                              sizeof(QnnDevice_PlatformInfo_t));
        // mem-copy 'hwDeviceInfo' to custom:platform.hwDevices
        std::memcpy(&(custPlatformInfoPtr->v1.hwDevices[0]),
                    &(custPlatformInfo.v1.hwDevices[0]),
                    sizeof(QnnDevice_HardwareDeviceInfo_t));

        // re-init custom:platform.hwDevice.cores ptr as above memcpy will overwrite malloc'ed ptr
        // address
        custPlatformInfoPtr->v1.hwDevices[0].v1.cores =
            (QnnDevice_CoreInfo_t*)((uint8_t*)(custPlatformInfoPtr) +
                                    sizeof(QnnDevice_PlatformInfo_t) +
                                    sizeof(QnnDevice_HardwareDeviceInfo_t) +
                                    sizeof(QnnDevice_DeviceInfoExtension_t));
        // mem-copy 'coreInfo' to custom:platform.hwDevice.cores
        for (uint32_t j = 0; j < devNumCores; ++j) {
          std::memcpy(&(custPlatformInfoPtr->v1.hwDevices[0].v1.cores[j]),
                      &(custPlatformInfo.v1.hwDevices[0].v1.cores[j]),
                      sizeof(QnnDevice_CoreInfo_t));
        }
      } else {
        QNN_ERROR("Failed to allocate memory for device platform info placeholder");
        return StatusCode::FAILURE;
      }
      // setup device Config base on above custom:platform info
      devConfigPtr->option       = QNN_DEVICE_CONFIG_OPTION_PLATFORM_INFO;
      devConfigPtr->hardwareInfo = const_cast<QnnDevice_PlatformInfo_t*>(custPlatformInfoPtr);
      QNN_DEBUG("Setting Device Config Option for Platform Info complete!");
    } else {
      if (socNumCores >= devNumCores) {
        QNN_ERROR(
            "SOC numCores[%d] reported by platform is out of bounds to support User numCores[%d]",
            socNumCores,
            devNumCores);
      }
      if (hwNumDevices > deviceID) {
        QNN_ERROR(
            "SOC numHwDevices[%d] reported by platform is out of bounds to support User "
            "deviceID[%d]",
            hwNumDevices,
            deviceID);
      }
    }
  }
  return returnStatus;
}

//hst
static std::unordered_map<std::string, Qnn_DeviceHandle_t> devicesHandles;
static std::unordered_map<std::string, uint32_t> devicesRefCounts;
static std::mutex devicesHandlesMutex;

static std::string makeDeviceKey(uint32_t deviceId, const std::vector<uint32_t>& coreIdVecIn) {
  std::vector<uint32_t> cores = coreIdVecIn;
  if (cores.empty()) { cores.push_back(0); } 
  std::sort(cores.begin(), cores.end());
  cores.erase(std::unique(cores.begin(), cores.end()), cores.end());
  std::ostringstream oss;
  oss << "d" << deviceId << "-c";
  for (size_t i = 0; i < cores.size(); ++i) {
    if (i) oss << ",";
    oss << cores[i];
  }
  return oss.str();
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::createDevice() {
  auto returnStatus = StatusCode::SUCCESS;
//add begin, no need to call setupDeviceConfig and getDevicePlatformInfo for cpu
  QNN_INFO("QnnSampleApp::createDevice, m_runInCpu=%d\n", m_runInCpu);
  if (true == m_runInCpu){
    if (nullptr != m_qnnFunctionPointers.qnnInterface.deviceCreate && nullptr == m_deviceHandle) {
        auto qnnStatus =
          m_qnnFunctionPointers.qnnInterface.deviceCreate(m_logHandle, nullptr, &m_deviceHandle);
          if (QNN_SUCCESS != qnnStatus && QNN_DEVICE_ERROR_UNSUPPORTED_FEATURE != qnnStatus) {
              QNN_WARN("CPU backend: deviceCreate returned error (0x%x), continuing without device handle", (unsigned int)qnnStatus);
              m_deviceHandle = nullptr;
          }
	  }
	  return returnStatus;
  }
//add end 20260309

  const uint32_t deviceId = m_multiCoreDeviceConfig.deviceId;
  std::string devKey = makeDeviceKey(deviceId, m_multiCoreDeviceConfig.coreIdVec);
  {
    std::lock_guard<std::mutex> lk(devicesHandlesMutex);
    auto it = devicesHandles.find(devKey);
    if (it != devicesHandles.end() && it->second != nullptr) {
      m_deviceHandle = it->second;
      devicesRefCounts[devKey] += 1;
      QNN_INFO("Reusing device handle for key=%s (refCount=%u)\n",
               devKey.c_str(), devicesRefCounts[devKey]);
      QNN_FUNCTION_EXIT_LOG;
      return StatusCode::SUCCESS;
    }
  }

  QnnDevice_Config_t devConfig = QNN_DEVICE_CONFIG_INIT;
  returnStatus = setupDeviceConfig(&devConfig, &m_multiCoreDeviceConfig);
  if (StatusCode::SUCCESS != returnStatus) {
    return returnStatus;
  }

  const QnnDevice_Config_t* deviceConfigs[] = {&devConfig, nullptr};
  if (nullptr != m_qnnFunctionPointers.qnnInterface.deviceCreate) {
    auto qnnStatus = m_qnnFunctionPointers.qnnInterface.deviceCreate(
        m_logHandle, deviceConfigs, &m_deviceHandle);
    if (QNN_SUCCESS != qnnStatus && QNN_DEVICE_ERROR_UNSUPPORTED_FEATURE != qnnStatus) {
      QNN_ERROR("Failed to create device");
      returnStatus = verifyFailReturnStatus(qnnStatus);
    } else {

      std::lock_guard<std::mutex> lk(devicesHandlesMutex);
      devicesHandles[devKey] = m_deviceHandle;
      devicesRefCounts[devKey] = 1;
      QNN_INFO("Created new device handle and cached for key=%s\n", devKey.c_str());
    }
    if (devConfig.hardwareInfo) {
      free(devConfig.hardwareInfo);
    }
  }
  return returnStatus;

}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::freeDevice() {
  QNN_INFO("qnn_app::QnnInferenceEngine::freeDevice begin\n");
  // INTENTIONAL — AISW-149462 resource-lifetime workaround.  The device
  // handle is shared process-wide across model engines; releasing it from one
  // engine's teardown can invalidate the handle while another engine still
  // uses it, producing use-after-free/double-release failures.  Keep device
  // ownership process-scoped and let process termination reclaim it.  The
  // refcount/free implementation below is retained for diagnosis only and is
  // deliberately unreachable.  Do not remove this early return or convert the
  // handle to per-engine ownership without redesigning and validating the
  // complete shared-device lifecycle across concurrent models.
  return StatusCode::SUCCESS;
  const uint32_t deviceId = m_multiCoreDeviceConfig.deviceId;
  std::string devKey = makeDeviceKey(deviceId, m_multiCoreDeviceConfig.coreIdVec);

  bool needRealFree = true;
  std::lock_guard<std::mutex> lk(devicesHandlesMutex);
  auto it = devicesHandles.find(devKey);
  auto rc = devicesRefCounts.find(devKey);
  if (it != devicesHandles.end() && rc != devicesRefCounts.end()
      && it->second == m_deviceHandle && m_deviceHandle != nullptr) {
    if (rc->second > 1) {
      rc->second -= 1;
      QNN_INFO("Decreased refCount for key=%s (refCount=%u)\n",
                devKey.c_str(), rc->second);
      needRealFree = false;
    } else {
      rc->second = 0;
      devicesHandles.erase(it);
      devicesRefCounts.erase(rc);
      QNN_INFO("RefCount reached zero for key=%s, will free device\n", devKey.c_str());
      needRealFree = true;
    }
  }

  if (needRealFree && nullptr != m_qnnFunctionPointers.qnnInterface.deviceFree) {
    QNN_INFO("m_qnnFunctionPointers.qnnInterface.deviceFree begin\n");
    auto qnnStatus = m_qnnFunctionPointers.qnnInterface.deviceFree(m_deviceHandle);
    if (QNN_SUCCESS != qnnStatus && QNN_DEVICE_ERROR_UNSUPPORTED_FEATURE != qnnStatus) {
      QNN_ERROR("Failed to free device");
      return verifyFailReturnStatus(qnnStatus);
    }
  }
  return StatusCode::SUCCESS;

}

// executeGraphs() that is currently used by qnn-sample-app's main.cpp.
// This function runs all the graphs present in model.so by reading
// inputs from input_list based files and writes output to .raw files.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::executeGraphs() {
  auto returnStatus = StatusCode::SUCCESS;
  for (size_t graphIdx = 0; graphIdx < m_graphsCount; graphIdx++) {
    QNN_DEBUG("Starting execution for graphIdx: %d", graphIdx);
    if (graphIdx >= m_inputFileLists.size()) {
      QNN_ERROR("No Inputs available for: %d", graphIdx);
      returnStatus = StatusCode::FAILURE;
      break;
    }
    Qnn_Tensor_t* inputs  = nullptr;
    Qnn_Tensor_t* outputs = nullptr;
    if (iotensor::StatusCode::SUCCESS !=
        m_ioTensor.setupInputAndOutputTensors(&inputs, &outputs, (*m_graphsInfo)[graphIdx])) {
      QNN_ERROR("Error in setting up Input and output Tensors for graphIdx: %d", graphIdx);
      returnStatus = StatusCode::FAILURE;
      break;
    }
    auto inputFileList = m_inputFileLists[graphIdx];
    auto graphInfo     = (*m_graphsInfo)[graphIdx];
    if (!inputFileList.empty()) {
      size_t totalCount           = inputFileList[0].size();
      size_t inputFileIndexOffset = 0;
      while (inputFileIndexOffset < totalCount) {
        iotensor::StatusCode iotReturnStatus;
        size_t numInputFilesPopulated;
        size_t batchSize;
        std::tie(iotReturnStatus, numInputFilesPopulated, batchSize) =
            m_ioTensor.populateInputTensors(graphIdx,
                                            inputFileList,
                                            inputFileIndexOffset,
                                            false,
                                            m_inputNameToIndex[graphIdx],
                                            inputs,
                                            graphInfo,
                                            m_inputDataType);
        if (iotensor::StatusCode::SUCCESS != iotReturnStatus) {
          returnStatus = StatusCode::FAILURE;
        }
        if (StatusCode::SUCCESS == returnStatus) {
          QNN_DEBUG("Successfully populated input tensors for graphIdx: %d", graphIdx);
          Qnn_ErrorHandle_t executeStatus = QNN_GRAPH_NO_ERROR;
          executeStatus =
              m_qnnFunctionPointers.qnnInterface.graphExecute(graphInfo.graph,
                                                              inputs,
                                                              graphInfo.numInputTensors,
                                                              outputs,
                                                              graphInfo.numOutputTensors,
                                                              m_profileBackendHandle,
                                                              nullptr);
          if (QNN_GRAPH_NO_ERROR != executeStatus) {
            returnStatus = StatusCode::FAILURE;
          }
          if (StatusCode::SUCCESS == returnStatus) {
            QNN_DEBUG("Successfully executed graphIdx: %d ", graphIdx);
#ifndef __hexagon__
            if (iotensor::StatusCode::SUCCESS !=
                m_ioTensor.writeOutputTensors(graphIdx,
                                              inputFileIndexOffset,
                                              graphInfo.graphName,
                                              outputs,
                                              graphInfo.numOutputTensors,
                                              m_outputDataType,
                                              m_graphsCount,
                                              m_outputPath,
                                              numInputFilesPopulated,
                                              batchSize)) {
              returnStatus = StatusCode::FAILURE;
            }
#endif
          }
          inputFileIndexOffset += numInputFilesPopulated;
        }
        if (StatusCode::SUCCESS != returnStatus) {
          QNN_ERROR("Execution of Graph: %d failed!", graphIdx);
          break;
        }
      }
    }
    m_ioTensor.tearDownInputAndOutputTensors(
        inputs, outputs, graphInfo.numInputTensors, graphInfo.numOutputTensors);
    inputs  = nullptr;
    outputs = nullptr;
    if (StatusCode::SUCCESS != returnStatus) {
      break;
    }
  }

  return returnStatus;
}

// #define DEBUG_INFERENCE 1
#ifdef DEBUG_INFERENCE

#define BUFSIZE             (256)

void bufferToFile(std::vector<uint8_t*>& buffers, std::vector<size_t>& size, std::string& data_name) {
    char data_path[BUFSIZE];
    
    QNN_DEBUG("Dump input data, input count = %d", size.size());

    for (int i = 0; i < size.size(); i++) {
        QNN_DEBUG("Dump input data, size = %d", size[i]);

        snprintf(data_path, BUFSIZE, data_name.c_str(), i);
        std::ofstream os(data_path, std::ofstream::binary);
        if (!os) {
            QNN_ERR("Failed to open file for writing: %s", data_path);
        }
        else {
            os.write(reinterpret_cast<char*>(&(*(buffers[i]))), size[i]);
        }
        os.close();
    }
}

// issue#24
void printDataTypes(std::vector<std::string>& vec) {
	std::cout << "[ ";
    for (size_t i = 0; i < vec.size(); ++i) {
        std::cout << vec[i] << " ";
    }
	std::cout << "]\n";
}

void printArrayOfVector(std::vector<std::vector<size_t>> arrayOfVectors){
      for (const auto& vec : arrayOfVectors) {
        std::cout << "[ ";
        for (size_t val : vec) {
            std::cout << val << " ";
        }
        std::cout << "]\n";
    }
}
#endif

// improve performance.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::setupInputAndOutputTensors()
{
  auto returnStatus = qnn::tools::iotensor::StatusCode::SUCCESS;

  for (size_t graphIdx = 0; graphIdx < m_graphsCount; graphIdx++) {
    // push nullptr so both tensors stay indexed by graphIdx
    if(!m_enabledGraphIndex.empty() && m_enabledGraphIndex[graphIdx] < 0){
      m_inputTensors.push_back(nullptr);
      m_outputTensors.push_back(nullptr);
      continue;
    }
    auto& graphInfo = (*m_graphsInfo)[graphIdx];
    Qnn_Tensor_t* inputs  = nullptr;
    Qnn_Tensor_t* outputs = nullptr;
    returnStatus = m_ioTensor.setupInputAndOutputTensors(&inputs, &outputs, graphInfo);
    if (qnn::tools::iotensor::StatusCode::SUCCESS != returnStatus) {
      QNN_ERROR("Error in setting up Input and output Tensors for graphIdx: %d\n", graphIdx);
      break;
    }else{
      m_inputTensors.push_back(inputs);
      m_outputTensors.push_back(outputs);
      QNN_INFO("setup tensors success\n");
    }
  }

  return static_cast<qnn_app::StatusCode>(returnStatus);
}

// improve performance.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::tearDownInputAndOutputTensors()
{
  // A partially initialized engine may have no graph metadata or fewer
  // tensor slots than m_graphsCount. Teardown must be safe from every
  // constructor/initialization failure point because shutdown() is also the
  // destructor path.
  if (m_graphsInfo == nullptr || *m_graphsInfo == nullptr) {
    m_inputTensors.clear();
    m_outputTensors.clear();
    return StatusCode::SUCCESS;
  }

  auto returnStatus = qnn::tools::iotensor::StatusCode::SUCCESS;
  const size_t initializedGraphs = std::min(
      static_cast<size_t>(m_graphsCount),
      std::min(m_inputTensors.size(), m_outputTensors.size()));

  for (size_t graphIdx = 0; graphIdx < initializedGraphs; graphIdx++) {
    auto& graphInfo = (*m_graphsInfo)[graphIdx];
    Qnn_Tensor_t* inputs  = m_inputTensors[graphIdx];
    Qnn_Tensor_t* outputs = m_outputTensors[graphIdx];
    if (inputs != nullptr || outputs != nullptr) {
      returnStatus = m_ioTensor.tearDownInputAndOutputTensors(
          inputs, outputs, graphInfo.numInputTensors, graphInfo.numOutputTensors);
    }
    m_inputTensors[graphIdx] = nullptr;
    m_outputTensors[graphIdx] = nullptr;
    if (qnn::tools::iotensor::StatusCode::SUCCESS != returnStatus) {
      QNN_ERROR("Error in tear down Input and output Tensors for graphIdx: %d", graphIdx);
      break;
    }
  }
  m_inputTensors.clear();
  m_outputTensors.clear();
  return static_cast<qnn_app::StatusCode>(returnStatus);
}

// issue#24
std::string dataTypeToString(Qnn_DataType_t dtype) {
    switch (dtype) {
      case QNN_DATATYPE_INT_8:   return "int8";
      case QNN_DATATYPE_INT_16:   return "int16";
      case QNN_DATATYPE_INT_32:   return "int32";
      case QNN_DATATYPE_INT_64:   return "int64";
      case QNN_DATATYPE_UINT_8:   return "uint8";
      case QNN_DATATYPE_UINT_16:   return "uint16";
      case QNN_DATATYPE_UINT_32:   return "uint32";
      case QNN_DATATYPE_UINT_64:   return "uint64";
      case QNN_DATATYPE_FLOAT_16:   return "float16";
      case QNN_DATATYPE_FLOAT_32:   return "float32";
      case QNN_DATATYPE_FLOAT_64:   return "float64";
      case QNN_DATATYPE_SFIXED_POINT_4:   return "sfp4";
      case QNN_DATATYPE_SFIXED_POINT_8:   return "sfp8";                                                                  
      case QNN_DATATYPE_SFIXED_POINT_16:   return "sfp16";  
      case QNN_DATATYPE_SFIXED_POINT_32:   return "sfp32";  
      case QNN_DATATYPE_UFIXED_POINT_4:   return "ufp4";  
      case QNN_DATATYPE_UFIXED_POINT_8:   return "ufp8";  
      case QNN_DATATYPE_UFIXED_POINT_16:   return "ufp16";  
      case QNN_DATATYPE_UFIXED_POINT_32:   return "ufp32";  
      case QNN_DATATYPE_BOOL_8:   return "bool_";                                      
      case QNN_DATATYPE_STRING:   return "string_"; 
      case QNN_DATATYPE_UNDEFINED:   return "UNDEFINED"; 
      default:  return "UNKNOWN";
    }
}

std::vector<std::vector<size_t>> qnn_app::QnnInferenceEngine::getInputShapes(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getInputShapes: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_inputShapes.find(graphIdx);
  if (it != m_inputShapes.end()) {
    return it->second;
  }

  auto graphInfo = (*m_graphsInfo)[graphIdx];
  Qnn_Tensor_t* inputs = m_inputTensors[graphIdx];
  if (nullptr == inputs) { return {}; }
  std::vector<std::vector<size_t>> shapes;
  for (size_t inputIdx = 0; inputIdx < graphInfo.numInputTensors; inputIdx++) {
    if (QNN_TENSOR_GET_DIMENSIONS(inputs[inputIdx]) == nullptr ||
        QNN_TENSOR_GET_RANK(inputs[inputIdx]) == 0) {
        continue;
    }
    std::vector<size_t> dims;
    m_ioTensor.fillDims(dims, QNN_TENSOR_GET_DIMENSIONS(inputs[inputIdx]),
                        QNN_TENSOR_GET_RANK(inputs[inputIdx]));
    shapes.push_back(dims);
  }
  m_inputShapes[graphIdx] = shapes;
#ifdef DEBUG_INFERENCE
  printf("[DEBUG]m_inputShapes[%zu]:", graphIdx);
  printArrayOfVector(shapes);
#endif
  return shapes;
}

std::string qnn_app::QnnInferenceEngine::getGraphName(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getGraphName: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_graphName.find(graphIdx);
  if (it != m_graphName.end()) {
    return it->second;
  }
  const char* name = (*m_graphsInfo)[graphIdx].graphName;
  std::string result = (nullptr != name) ? name : "";
  m_graphName[graphIdx] = result;
  return result;
}

std::vector<std::string> qnn_app::QnnInferenceEngine::getInputName(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getInputName: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_inputName.find(graphIdx);
  if (it != m_inputName.end()) {
    return it->second;
  }

  auto graphInfo = (*m_graphsInfo)[graphIdx];
  Qnn_Tensor_t* inputs = m_inputTensors[graphIdx];
  if (nullptr == inputs) { return {}; }
  std::vector<std::string> names;
  for (size_t inputIdx = 0; inputIdx < graphInfo.numInputTensors; inputIdx++) {
    names.push_back(QNN_TENSOR_GET_NAME(inputs[inputIdx]));
  }
  m_inputName[graphIdx] = names;
  return names;
}


std::vector<std::string> qnn_app::QnnInferenceEngine::getOutputName(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getOutputName: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_outputName.find(graphIdx);
  if (it != m_outputName.end()) {
    return it->second;
  }

  auto graphInfo = (*m_graphsInfo)[graphIdx];
  Qnn_Tensor_t* outputs  = m_outputTensors[graphIdx];
  if (nullptr == outputs) { return {}; }  // no tensors set up for this graph
  std::vector<std::string> names;
  for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
    names.push_back(QNN_TENSOR_GET_NAME(outputs[outputIdx]));
  }
  m_outputName[graphIdx] = names;
  return names;
}

std::vector<std::string> qnn_app::QnnInferenceEngine::getInputDataType(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getInputDataType: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_inputDataType_s.find(graphIdx);
  if (it != m_inputDataType_s.end()) {
    return it->second;
  }

  auto graphInfo = (*m_graphsInfo)[graphIdx];
  Qnn_Tensor_t* inputs  = m_inputTensors[graphIdx];
  if (nullptr == inputs) { return {}; }  // no tensors set up for this graph
  std::vector<std::string> dtypes;
  for (size_t inputIdx = 0; inputIdx < graphInfo.numInputTensors; inputIdx++) {
    dtypes.push_back(dataTypeToString(QNN_TENSOR_GET_DATA_TYPE(inputs[inputIdx])));
  }
  m_inputDataType_s[graphIdx] = dtypes;
#ifdef DEBUG_INFERENCE
  printf("[DEBUG]m_inputDataType_s[%zu]:", graphIdx);
  printDataTypes(dtypes);
#endif
  return dtypes;
}

std::vector<std::vector<size_t>> qnn_app::QnnInferenceEngine::getOutputShapes(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getOutputShapes: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_outputShapes.find(graphIdx);
  if (it != m_outputShapes.end()) {
    return it->second;
  }

  std::vector<std::vector<size_t>> shapes;
  auto graphInfo = (*m_graphsInfo)[graphIdx];
  Qnn_Tensor_t* outputs = m_outputTensors[graphIdx];
  if (nullptr == outputs) {
    QNN_ERROR("getOutputShapes: no output tensors for graph %zu", graphIdx);
    return {};
  }
  for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
    if (QNN_TENSOR_GET_DIMENSIONS(outputs[outputIdx]) == nullptr ||
        QNN_TENSOR_GET_RANK(outputs[outputIdx]) == 0) {
        continue;
    }
    std::vector<size_t> dims;
    m_ioTensor.fillDims(dims, QNN_TENSOR_GET_DIMENSIONS(outputs[outputIdx]),
                        QNN_TENSOR_GET_RANK(outputs[outputIdx]));
    shapes.push_back(dims);
  }
  m_outputShapes[graphIdx] = shapes;

#ifdef DEBUG_INFERENCE
  printf("[DEBUG]m_outputShapes[%zu]:", graphIdx);
  printArrayOfVector(shapes);
#endif
  return shapes;
}

std::vector<std::string> qnn_app::QnnInferenceEngine::getOutputDataType(size_t graphIdx){
  if (nullptr == m_graphsInfo || graphIdx >= m_graphsCount) {
    QNN_ERROR("getOutputDataType: invalid graphIdx: %zu, graphsCount: %zu", graphIdx, m_graphsCount);
    return {};
  }
  auto it = m_outputDataType_s.find(graphIdx);
  if (it != m_outputDataType_s.end()) {
    return it->second;
  }

  std::vector<std::string> dtypes;
  auto graphInfo = (*m_graphsInfo)[graphIdx];
  Qnn_Tensor_t* outputs = m_outputTensors[graphIdx];
  if (nullptr == outputs) {
    QNN_ERROR("getOutputDataType: no output tensors for graph %zu", graphIdx);
    return {};
  }
  for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
    Qnn_DataType_t dims_outputDataType = QNN_TENSOR_GET_DATA_TYPE(outputs[outputIdx]);
    dtypes.push_back(dataTypeToString(dims_outputDataType));
  }
  m_outputDataType_s[graphIdx] = dtypes;

#ifdef DEBUG_INFERENCE
  printf("[DEBUG]m_outputDataType_s[%zu]:", graphIdx);
  printDataTypes(dtypes);
#endif
  return dtypes;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::executeGraphsBuffers(std::vector<uint8_t*>& inputBuffers, 
                                                                      std::vector<uint8_t*>& outputBuffers, std::vector<size_t>& outputSize,
                                                                      std::string perfProfile, size_t graphIndex, size_t share_memory_size,
                                                                      bool pooledOutputs, InferenceTimings* timings) {
  auto returnStatus = StatusCode::SUCCESS;
  // Timing points of this call (see InferenceTimings.hpp). Cheap enough to take unconditionally: a
  // few steady_clock reads per inference; they are only reported when the caller asks for 'timings'.
  const auto tStart = qai_timing::Clock::now();
  auto tExecBegin   = tStart;
  auto tExecEnd     = tStart;
  uint64_t profileReadUs = 0;
  const bool wantProfile = timings != nullptr && timings->want_profile;
  if (timings) {
    *timings = InferenceTimings{};
    timings->want_profile = wantProfile;  // the request is kept, the results are reset
  }

  if (nullptr == m_graphsInfo || nullptr == (*m_graphsInfo)) {
    QNN_ERROR("m_graphsInfo is nullptr");
    return StatusCode::FAILURE;
  }
  if (graphIndex >= m_graphsCount) {
    QNN_ERROR("Invalid graphIndex: %zu, graphsCount: %zu", graphIndex, m_graphsCount);
    return StatusCode::FAILURE;
  }
  if (inputBuffers.empty()) {
    QNN_ERROR("inputBuffers is empty");
    return StatusCode::FAILURE;
  }

  // We push '12345' to 'outputSize' in function 'ModelRun@main.cpp@SvcQNNHelpper.exe'. In this case, share memory will not be freed, we can use the share memory as output buffer directly.
  bool shareMemory = false;
  uint8_t* const* pShareBuffer_slot = &inputBuffers[0];
  uint8_t* pShareBuffer = *pShareBuffer_slot;
  if (outputSize.size() == 1 && outputSize[0] == 12345) {
      shareMemory = true;
      outputSize.clear();

      // Find the share buffer entry point, the smalest point address in 'inputBuffers'.
      for (size_t i = 0; i < inputBuffers.size(); i++) {
          if (pShareBuffer > inputBuffers[i])
              pShareBuffer = inputBuffers[i];
      }
  }

  // printf("m_graphsCount = %d\n", m_graphsCount);
  
  size_t graphIdx = graphIndex; // Only run one graph at a time.
  // for (size_t graphIdx = 0; graphIdx < m_graphsCount; graphIdx++) {
    // printf("Starting execution for graphIdx: %d\n", (int)graphIdx);

  QNN_DEBUG("Starting execution for graphIdx: %d", graphIdx);
    //if (graphIdx >= inputBuffers.size()) {
    //  QNN_ERROR("No Inputs available for: %d", graphIdx);
    //  returnStatus = StatusCode::FAILURE;
    //  return returnStatus;
    //}

    // improve performance.

    Qnn_Tensor_t* inputs = m_inputTensors[graphIdx];
    Qnn_Tensor_t* outputs = m_outputTensors[graphIdx];

  auto graphInfo = (*m_graphsInfo)[graphIdx];

  if (nullptr == inputs || nullptr == outputs) {
    QNN_ERROR("inputs/outputs is nullptr for graphIdx: %zu", graphIdx);
    return StatusCode::FAILURE;
  }

  // When using shared memory, validate share_memory_size is sufficient for the provided input buffers.
  // NOTE: Only validate when share_memory_size > 0. If share_memory_size == 0, treat it as "unknown/unlimited".
  if (shareMemory && share_memory_size > 0) {
    if (inputBuffers.size() != graphInfo.numInputTensors) {
      QNN_ERROR("Incorrect amount of Input Buffers for graphIdx: %zu. Expected: %d, received: %zu", graphIdx, graphInfo.numInputTensors, inputBuffers.size());
      return StatusCode::FAILURE;
    }

    size_t requiredInputBytesTotal = 0;
    for (size_t inputIdx = 0; inputIdx < graphInfo.numInputTensors; inputIdx++) {
      std::vector<size_t> dims;
      if (QNN_TENSOR_GET_DIMENSIONS(inputs[inputIdx]) == nullptr ||
        QNN_TENSOR_GET_RANK(inputs[inputIdx]) == 0) {
        QNN_ERROR("Input tensor %zu has nullptr dimensions or rank == 0", inputIdx);
        return StatusCode::FAILURE;
      }
      m_ioTensor.fillDims(dims, QNN_TENSOR_GET_DIMENSIONS(inputs[inputIdx]), QNN_TENSOR_GET_RANK(inputs[inputIdx]));

      size_t bytesNeeded = 0;
      const Qnn_DataType_t inDtype = QNN_TENSOR_GET_DATA_TYPE(inputs[inputIdx]);
      if (m_inputDataType == InputDataType::FLOAT && inDtype != QNN_DATATYPE_FLOAT_32) {
        // Caller provides float32 input when model expects non-float input (conversion path).
        bytesNeeded = datautil::calculateElementCount(dims) * sizeof(float);
      } else {
        datautil::StatusCode duStatus;
        std::tie(duStatus, bytesNeeded) = datautil::calculateLength(dims, inDtype);
        if (datautil::StatusCode::SUCCESS != duStatus ||
        bytesNeeded == 0) {
          QNN_ERROR("Failed to calculate native input size for inputIdx: %zu", inputIdx);
          return StatusCode::FAILURE;
        }
      }

      // Compute the span end offset (relative to shared memory base) for this input buffer.
      const uintptr_t baseAddr = reinterpret_cast<uintptr_t>(pShareBuffer);
      const uintptr_t currAddr = reinterpret_cast<uintptr_t>(inputBuffers[inputIdx]);
      if (currAddr < baseAddr) {
        QNN_ERROR("Invalid shared buffer layout: inputIdx=%zu is below shared base pointer", inputIdx);
        return StatusCode::FAILURE;
      }
      const uintptr_t deltaAddr = currAddr - baseAddr;
      if (deltaAddr > (std::numeric_limits<size_t>::max)()) {
        QNN_ERROR("share memory size overflow while converting input offset");
        return StatusCode::FAILURE;
      }
      const size_t offsetBytes = static_cast<size_t>(deltaAddr);
      if (offsetBytes > (std::numeric_limits<size_t>::max)() - bytesNeeded) {
        QNN_ERROR("share memory size overflow while accumulating required input bytes");
        return StatusCode::FAILURE;
      }
      const size_t endBytes = offsetBytes + bytesNeeded;
      if (requiredInputBytesTotal < endBytes) {
        requiredInputBytesTotal = endBytes;
      }
      if (requiredInputBytesTotal > share_memory_size) {
        QNN_ERROR("share memory size(%zu) is insufficient for inputs. required=%zu bytes, graphIdx=%zu", share_memory_size, requiredInputBytesTotal, graphIdx);
        return StatusCode::FAILURE;
      }
    }

    QNN_DEBUG("share memory size(%zu) is enough for inputs. required=%zu bytes, graphIdx=%zu",
    share_memory_size, requiredInputBytesTotal, graphIdx);
  }

    // printf("graphName: %s, numInputTensors: %d, numOutputTensors: %d\n", graphInfo.graphName, graphInfo.numInputTensors, graphInfo.numOutputTensors);

    if (!inputBuffers.empty()) {
      //size_t totalCount = inputFileList[0].size();
      //while (!inputFileList[0].empty()) 
      {
          // size_t startIdx = 0;  // (totalCount - inputFileList[0].size());

          // Zero-copy I/O (see zeroCopyIoEnabled()). The tensors are RAW client-buffer tensors, so QNN
          // can read the inputs from, and write the outputs to, the caller's memory directly. The
          // bindings point the tensors at that memory for this call only and are undone right after
          // graphExecute() (or on any early exit), so the tensors always end up owning their own
          // buffers again.
          const bool zeroCopyIo = zeroCopyIoEnabled();
          // Inputs are bound in place only for in-process calls. A non-zero 'share_memory_size' means
          // the inputs live in a QNNContextProc shared-memory mapping (QAIAppSvc ModelRun()): those
          // are still copied into the tensors' own buffers, so QNN never reads the cross-process
          // mapping directly. The outputs of such calls go to private buffers first either way.
          const bool zeroCopyInputs = zeroCopyIo && !shareMemory && 0 == share_memory_size;

          // Output buffers QNN writes into directly (zero-copy outputs). Declared before 'binding' so
          // it is destroyed after it: a buffer is never released while a tensor still points at it.
          // An entry is cleared once ownership moved to 'outputBuffers'; whatever is left when this
          // scope is left (failure paths) is released here.
          std::vector<uint8_t*> directOutputs(graphInfo.numOutputTensors, nullptr);
          struct DirectOutputsReleaser {
            std::vector<uint8_t*>& buffers;
            bool pooled;
            ~DirectOutputsReleaser() {
              for (uint8_t* p : buffers) {
                if (p) { if (pooled) QNN_OutputPoolRelease(p); else free(p); }
              }
            }
          } directOutputsReleaser{directOutputs, pooledOutputs};

          iotensor::ClientBufferBinding binding(static_cast<size_t>(graphInfo.numInputTensors) +
                                                static_cast<size_t>(graphInfo.numOutputTensors));

          if (zeroCopyInputs) {
            if (iotensor::StatusCode::SUCCESS !=
              m_ioTensor.bindInputTensors((uint32_t)graphIdx, inputBuffers, inputs, graphInfo, m_inputDataType, binding)) {
              returnStatus = StatusCode::FAILURE;
            }
          } else if (iotensor::StatusCode::SUCCESS !=
            m_ioTensor.populateInputTensors((uint32_t)graphIdx, inputBuffers, inputs, graphInfo, m_inputDataType)) {
            returnStatus = StatusCode::FAILURE;
          }

#ifdef DEBUG_INFERENCE
          std::vector<size_t> inputSize;
          m_ioTensor.getTensorsSize(&inputs, (*m_graphsInfo)[graphIdx].numInputTensors, (*m_graphsInfo)[graphIdx].inputTensors, inputSize);
          std::string data_name = "input_%d.raw";
          bufferToFile(inputBuffers, inputSize, data_name);
#endif

        if (StatusCode::SUCCESS == returnStatus) {
          QNN_DEBUG("Successfully populated input tensors for graphIdx: %d", graphIdx);

          // Output buffer allocation. Non-shared outputs are handed to the caller, who owns them:
          //  - pooledOutputs == false: plain malloc, caller free()s (legacy contract).
          //  - pooledOutputs == true : taken from the output pool, caller returns them with
          //                            QNN_OutputPoolRelease() so large blocks are recycled instead
          //                            of paying page faults / decommit on every inference.
          // Either way the reported bytes of each buffer are written by the backend or below, so it is
          // never zero-filled.
          auto allocOutput = [&](size_t bytes) -> uint8_t* {
            return static_cast<uint8_t*>(pooledOutputs ? QNN_OutputPoolAlloc(bytes) : malloc(bytes));
          };
          auto releaseOutput = [&](void* p) {
            if (pooledOutputs) QNN_OutputPoolRelease(p); else free(p);
          };
          // On failure the callers treat the call as "no outputs" and never free what we pushed,
          // so give back the buffers produced by this call (shared memory is not ours to free).
          const size_t outputsBefore = outputBuffers.size();
          const size_t sizesBefore   = outputSize.size();
          auto discardOutputs = [&]() {
            if (!shareMemory) {
              for (size_t k = outputsBefore; k < outputBuffers.size(); k++) releaseOutput(outputBuffers[k]);
            }
            outputBuffers.resize(outputsBefore);
            outputSize.resize(sizesBefore);
          };

          // Zero-copy outputs: an output whose bytes need no conversion (float32 tensor, or NATIVE_ONLY)
          // is written by QNN straight into the buffer that is handed to the caller, which removes one
          // full copy of the output data (36 MB per call for a 18 layer KV-cache output). Outputs that
          // are converted (FLOAT_ONLY with a non-float32 tensor) and shared-memory outputs (packed
          // into the caller's region) keep going through the tensor's own buffer.
          //
          // Each buffer gets the full capacity of the tensor's own buffer (clientBuf.dataSize, set from
          // the dimensions at tensor creation), which the binding keeps as the dataSize QNN may fill.
          // It must NOT be sized from the tensor's current dimensions: the backend may change the
          // dimensions of an output on every execution (dynamic output shapes, see QnnGraph_execute()),
          // so before graphExecute() they are those of the previous call, which can be smaller than
          // what this call writes. The actual sizes are read from the tensors after graphExecute().
          std::vector<size_t> directCapacity(graphInfo.numOutputTensors, 0);
          if (zeroCopyIo && !shareMemory) {
            for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
              if (QNN_TENSOR_GET_DATA_TYPE(outputs[outputIdx]) != QNN_DATATYPE_FLOAT_32 &&
                  m_outputDataType != OutputDataType::NATIVE_ONLY) {
                continue;
              }
              const size_t capacity = QNN_TENSOR_GET_CLIENT_BUF(outputs[outputIdx]).dataSize;
              if (0 == capacity) {
                continue;  // capacity unknown: keep the copying path for this output
              }
              uint8_t* direct = allocOutput(capacity);
              if (!direct) {
                QNN_ERROR("Failed to allocate output buffer for outputIdx: %d", outputIdx);
                return StatusCode::FAILURE;  // 'directOutputsReleaser' gives back what was allocated
              }
              directOutputs[outputIdx]  = direct;
              directCapacity[outputIdx] = capacity;
              binding.bind(&outputs[outputIdx], direct);
            }
          }

          Qnn_ErrorHandle_t executeStatus = QNN_GRAPH_NO_ERROR;

          tExecBegin = qai_timing::Clock::now();
          executeStatus =
              m_qnnFunctionPointers.qnnInterface.graphExecute(graphInfo.graph,
                                                              inputs,
                                                              graphInfo.numInputTensors,
                                                              outputs,
                                                              graphInfo.numOutputTensors,
                                                              m_profileBackendHandle,
                                                              nullptr);
          tExecEnd = qai_timing::Clock::now();

          // QNN is done with the caller's memory: give every tensor its own buffer back.
          binding.restore();

          // The profile handle is re-used by every execution, so right now it holds exactly this
          // call's events. Read them only when the caller asked for them and profiling is on.
          if (wantProfile && QNN_GRAPH_NO_ERROR == executeStatus && m_profileBackendHandle != nullptr) {
            readProfileSample(timings->profile);
            profileReadUs = timings->profile.read_us;
          }

          // The per-call perf profile is ignored: boost/reset around a single graphExecute costs
          // 4 synchronous RPCs, cannot reach full clock in time, and its reset overwrites a held
          // SetPerfProfileGlobal(). Use SetPerfProfileGlobal()/RelPerfProfileGlobal() for the whole
          // task instead. Say so once per process, so code written for the released behaviour
          // does not lose its speed-up silently.
          if ("default" != perfProfile) {
            static std::atomic<bool> s_warned{false};
            if (!s_warned.exchange(true)) {
              QNN_WARN("Inference(perf_profile='%s') is ignored; "
                       "use PerfProfile.SetPerfProfileGlobal() after loading the model.",
                       perfProfile.c_str());
            }
          }

          // The profile events are only read to be logged at INFO level (getProfilingEvent() reads
          // them on demand), so skip walking them after every inference when INFO is not enabled.
          if (ProfilingLevel::OFF != m_profilingLevel && infoLoggingActive()) {
            extractBackendProfilingInfo(m_profileBackendHandle);
          }

          if (QNN_GRAPH_NO_ERROR != executeStatus) {
            returnStatus = StatusCode::FAILURE;
          }

          if (StatusCode::SUCCESS == returnStatus) {
            QNN_DEBUG("Successfully executed graphIdx: %d ", graphIdx);

            // Pre-calc each output write size once, from the output tensors as graphExecute() left
            // them (it may update their dimensions, e.g. for dynamic output shapes, so this must not be
            // done before the call), then:
            // 1) use it for the single shared-memory size validation
            // 2) use it to advance offset during output packing
            // 3) use it to report the size of each output buffer
            std::vector<size_t> outNativeBytes(graphInfo.numOutputTensors, 0);
            std::vector<size_t> outFloatBytes(graphInfo.numOutputTensors, 0);
            std::vector<size_t> outBytesToWrite(graphInfo.numOutputTensors, 0);
            std::vector<Qnn_DataType_t> outDtypes(graphInfo.numOutputTensors, QNN_DATATYPE_UNDEFINED);
            for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
              std::vector<size_t> dims;
              m_ioTensor.fillDims(dims, QNN_TENSOR_GET_DIMENSIONS(outputs[outputIdx]), QNN_TENSOR_GET_RANK(outputs[outputIdx]));
              const Qnn_DataType_t outDtype = QNN_TENSOR_GET_DATA_TYPE(outputs[outputIdx]);
              outDtypes[outputIdx] = outDtype;

              datautil::StatusCode duStatus;
              std::tie(duStatus, outNativeBytes[outputIdx]) = datautil::calculateLength(dims, outDtype);
              if (datautil::StatusCode::SUCCESS != duStatus || outNativeBytes[outputIdx] == 0) {
                QNN_ERROR("Failed to calculate native output size for outputIdx: %d", outputIdx);
                return StatusCode::FAILURE;
              }
              outFloatBytes[outputIdx] = datautil::calculateElementCount(dims) * sizeof(float);

              if (outDtype != QNN_DATATYPE_FLOAT_32 && m_outputDataType == OutputDataType::FLOAT_ONLY) {
                outBytesToWrite[outputIdx] = outFloatBytes[outputIdx];
              } else {
                outBytesToWrite[outputIdx] = outNativeBytes[outputIdx];
              }
            }

            // When using shared memory output, validate share_memory_size before writing any output.
            // NOTE: Only validate when share_memory_size > 0. If share_memory_size == 0, treat it as "unknown/unlimited".
            if (shareMemory && share_memory_size > 0) {
              size_t requiredBytesTotal = 0;
              for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
                if (requiredBytesTotal > (std::numeric_limits<size_t>::max)() - outBytesToWrite[outputIdx]) {
                  QNN_ERROR("share memory size overflow while accumulating required bytes");
                  return StatusCode::FAILURE;
                }
                requiredBytesTotal += outBytesToWrite[outputIdx];
                if (requiredBytesTotal > share_memory_size) {
                  QNN_ERROR("share memory size(%zu) is insufficient. required=%zu bytes, graphIdx=%zu",
                            share_memory_size, requiredBytesTotal, graphIdx);
                  return StatusCode::FAILURE;
                }
              }

              QNN_DEBUG("share memory size(%zu) is enough for outputs. required=%zu bytes, graphIdx=%zu", share_memory_size, requiredBytesTotal, graphIdx);
            }

            // populate output buffer directly
            size_t offset = 0;
            for (size_t outputIdx = 0; outputIdx < graphInfo.numOutputTensors; outputIdx++) {
                QNN_DEBUG("Writing output for outputIdx: %d", outputIdx);

                const Qnn_DataType_t outDtype = outDtypes[outputIdx];
                const size_t nativeBytes      = outNativeBytes[outputIdx];
                const size_t floatBytes       = outFloatBytes[outputIdx];
                const size_t bytesToWrite     = outBytesToWrite[outputIdx];

                uint8_t* buffer = nullptr;      // what we finally push to outputBuffers
                float*   floatBuffer = nullptr; // used only for FLOAT_ONLY conversion path

                // NOTE:
                // - When shareMemory is enabled, caller provides a shared region and we pack outputs
                //   sequentially into it. We must advance offset by the *actual* bytes we write.
                // - For FLOAT_ONLY we write floatBytes; for NATIVE_ONLY we write nativeBytes.

                // Zero-copy output: QNN wrote it into directOutputs[outputIdx] (directCapacity[outputIdx]
                // bytes, see above). The tensor has its own buffer back since binding.restore().
                if (directOutputs[outputIdx] != nullptr && nativeBytes > directCapacity[outputIdx]) {
                    QNN_ERROR("Output %d has %zu bytes, more than its %zu byte buffer",
                              outputIdx, nativeBytes, directCapacity[outputIdx]);
                    discardOutputs();
                    return StatusCode::FAILURE;  // 'directOutputsReleaser' releases the direct buffers
                }
                // It is handed to the caller as is, unless graphExecute() changed its data type (some
                // ops may) so that it has to be converted after all: then its bytes are moved into the
                // tensor's own buffer (the same capacity), which the branches below convert like any
                // other output, and the direct buffer stays with 'directOutputsReleaser'.
                const bool directAsIs = directOutputs[outputIdx] != nullptr &&
                                        !(outDtype != QNN_DATATYPE_FLOAT_32 &&
                                          m_outputDataType == OutputDataType::FLOAT_ONLY);
                if (directOutputs[outputIdx] != nullptr && !directAsIs) {
                    memcpy(QNN_TENSOR_GET_CLIENT_BUF(&(outputs[outputIdx])).data,
                           directOutputs[outputIdx],
                           nativeBytes);
                }

                if (directAsIs) {
                    // It is released by 'directOutputsReleaser' until it is pushed to outputBuffers.
                    QNN_DEBUG("Output %d was written directly by the backend", outputIdx);
                    buffer = directOutputs[outputIdx];
                }
                else if (outDtype == QNN_DATATYPE_FLOAT_32) {
                    QNN_DEBUG("Writing in output->dataType == QNN_DATATYPE_FLOAT_32");
                    // For float output tensor, outputDataType has no effect (same behavior as IOTensor::writeOutputTensors). 
                    if (shareMemory) {
                      buffer = pShareBuffer + offset;
                    } else {
                      buffer = allocOutput(nativeBytes);
                      if (!buffer) {
                        QNN_ERROR("Failed to allocate output buffer for outputIdx: %d", outputIdx);
                        discardOutputs();
                        return StatusCode::FAILURE;
                      }
                    }
                    memcpy(buffer,
                          reinterpret_cast<uint8_t*>(QNN_TENSOR_GET_CLIENT_BUF(&(outputs[outputIdx])).data),
                          nativeBytes);
                }
                else if (m_outputDataType == OutputDataType::FLOAT_ONLY) {
                    QNN_DEBUG("Writing in output->dataType == OutputDataType::FLOAT_ONLY");
                    if (shareMemory) {
                      floatBuffer = reinterpret_cast<float*>(pShareBuffer + offset);
                    } else {
                      // Allocate the destination ourselves (pool or malloc) and let convertToFloat
                      // write the converted values straight into it: no calloc zero-fill, no extra copy.
                      floatBuffer = reinterpret_cast<float*>(allocOutput(floatBytes));
                      if (!floatBuffer) {
                        QNN_ERROR("Failed to allocate float output buffer for outputIdx: %d", outputIdx);
                        discardOutputs();
                        return StatusCode::FAILURE;
                      }
                    }
                    auto ioReturnStatus = m_ioTensor.convertToFloat(&floatBuffer, &outputs[outputIdx]);
                    if (iotensor::StatusCode::SUCCESS != ioReturnStatus) {
                        QNN_ERROR("failure in convertToFloat");
                        // convertToFloat never frees a caller-provided buffer.
                        if (!shareMemory) releaseOutput(floatBuffer);
                        discardOutputs();
                        return StatusCode::FAILURE;
                    }
                    buffer = reinterpret_cast<uint8_t*>(floatBuffer);
                }
                else if (m_outputDataType == OutputDataType::NATIVE_ONLY) {
                    QNN_DEBUG("Writing in output->dataType == OutputDataType::NATIVE_ONLY");

                    // Native-only: write as-is (no convertToFloat), equivalent to IOTensor::writeOutputTensor(). 
                    if (shareMemory) {
                      buffer = pShareBuffer + offset;
                    } else {
                      buffer = allocOutput(nativeBytes);
                      if (!buffer) {
                        QNN_ERROR("Failed to allocate native output buffer for outputIdx: %d", outputIdx);
                        discardOutputs();
                        return StatusCode::FAILURE;
                      }
                    }
                    memcpy(buffer,
                          reinterpret_cast<uint8_t*>(QNN_TENSOR_GET_CLIENT_BUF(&(outputs[outputIdx])).data),
                          nativeBytes);
                }
                else {
                    QNN_ERROR("Can't handle unknown data type: %d", m_outputDataType);
                    discardOutputs();
                    return StatusCode::FAILURE;
                }

                if (shareMemory) {
                  offset += bytesToWrite;
                }

                if (buffer) {
                    outputBuffers.push_back(buffer);
                    if (buffer == directOutputs[outputIdx]) {
                        directOutputs[outputIdx] = nullptr;  // ownership moved to 'outputBuffers'
                    }
                    // Report the exact bytes of this output buffer.
                    // - FLOAT_ONLY: floatBytes
                    // - NATIVE_ONLY / float32 tensor: nativeBytes
                    size_t reportedBytes = (m_outputDataType == OutputDataType::FLOAT_ONLY && outDtype != QNN_DATATYPE_FLOAT_32)
                                            ? floatBytes
                                            : nativeBytes;
                    outputSize.push_back(reportedBytes);
                }
            }
            // QNN_ERROR("output buffer size: %d\n", outputBuffers.size());

#ifdef DEBUG_INFERENCE
                      std::string data_name = "output_%d.raw";
                      bufferToFile(outputBuffers, outputSize, data_name);
#endif
          }
        }
        if (StatusCode::SUCCESS != returnStatus) {
          QNN_ERROR("Execution of Graph: %d failed!", graphIdx);
          return returnStatus;
        }
      }
    }
  // }  // End of for.

  if (timings && StatusCode::SUCCESS == returnStatus) {
    const auto tEnd = qai_timing::Clock::now();
    timings->engine_valid    = true;
    timings->input_prep_us   = qai_timing::elapsedUs(tStart, tExecBegin);
    timings->execute_us      = qai_timing::elapsedUs(tExecBegin, tExecEnd);
    // The read-out of the profile events is observer overhead, not output post-processing.
    const uint64_t post      = qai_timing::elapsedUs(tExecEnd, tEnd);
    timings->output_post_us  = post > profileReadUs ? post - profileReadUs : 0;
    timings->engine_total_us = qai_timing::elapsedUs(tStart, tEnd);
  }
  return returnStatus;
}

// zw.
qnn_app::StatusCode qnn_app::QnnInferenceEngine::freeGraphs() {
  if (m_graphsInfo == nullptr || *m_graphsInfo == nullptr) {
    m_graphsInfo = nullptr;
    m_graphsCount = 0;
    return StatusCode::SUCCESS;
  }
  const auto status = qnn_wrapper_api::freeGraphsInfo(&m_graphsInfo, m_graphsCount);
  m_graphsInfo = nullptr;
  m_graphsCount = 0;
  return status == qnn_wrapper_api::MODEL_NO_ERROR
             ? StatusCode::SUCCESS
             : StatusCode::FAILURE;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::initializeLog() {
  // initialize logging in the backend
  if (log::isLogInitialized()) {
    auto logCallback = log::getLogCallback();
    auto logLevel    = log::getLogLevel();
    QNN_INFO("Initializing logging in the backend. Callback: [%p], Log Level: [%d]", logCallback, logLevel);
    if (QNN_SUCCESS !=
        m_qnnFunctionPointers.qnnInterface.logCreate(logCallback, logLevel, &m_logHandle)) {
      QNN_WARN("Unable to initialize logging in the backend.");
    }
  } else {
    QNN_WARN("Logging not available in the backend.");
  }
  return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::setLogLevel(QnnLog_Level_t logLevel) {
    if (QNN_SUCCESS != m_qnnFunctionPointers.qnnInterface.logSetLogLevel(m_logHandle, logLevel)) {
        QNN_WARN("Unable to set logging level in the backend.");
    }

    return StatusCode::SUCCESS;
}

// Performance Setting for HTP
qnn_app::StatusCode qnn_app::QnnInferenceEngine::initializePerformance() {
    if (m_isGpu || m_runInCpu) {
        QNN_DEBUG("Skipping HTP performance initialization for GPU/CPU backend");
        return StatusCode::SUCCESS;
    }
    QnnDevice_Infrastructure_t deviceInfra = nullptr;
    Qnn_ErrorHandle_t infraStatus = m_qnnFunctionPointers.qnnInterface.deviceGetInfrastructure(&deviceInfra);
    if (QNN_SUCCESS != infraStatus) {
        if (QNN_DEVICE_ERROR_UNSUPPORTED_FEATURE == infraStatus) {
            // Non-HTP backends do not expose device power infrastructure.
            m_runInCpu = true;
            return StatusCode::SUCCESS;
        }
        QNN_ERROR("Failure in deviceGetInfrastructure()");
        return StatusCode::FAILURE;
    }

    QnnHtpDevice_Infrastructure_t* htpInfra = static_cast<QnnHtpDevice_Infrastructure_t*>(deviceInfra);
    m_perfInfra = htpInfra->perfInfra;
    uint32_t deviceId = m_multiCoreDeviceConfig.deviceId;

    std::vector<uint32_t> coreIds = m_multiCoreDeviceConfig.coreIdVec;
    if (coreIds.empty()) coreIds.push_back(0);

    m_powerConfigIds.clear();
    m_powerConfigIds.reserve(coreIds.size());
    for (uint32_t coreId : coreIds) {
        uint32_t cfgId = 0;
        QNN_INFO("qnn_app::QnnInferenceEngine::initializePerformance,deviceId=%u, coreId=%u\n", deviceId, coreId);
        if (QNN_SUCCESS != m_perfInfra.createPowerConfigId(deviceId, coreId, &cfgId)) {
            QNN_ERROR("Failure in createPowerConfigId() for coreId=%u", coreId);
            return StatusCode::FAILURE;
        }
        m_powerConfigIds.push_back(cfgId);
    }
    m_powerConfigId = m_powerConfigIds.front();
    m_isPerformanceInitialized = true;

    // Publish power-config-ids and apply any pending global perf profile
    // under the same lock to avoid races with concurrent Set/Rel calls.
    {
        std::lock_guard<std::mutex> lock(sg_perf_mutex);
        // Cache the HTP infrastructure together with the ids, unconditionally: Set/Rel
        // must not query it later through sg_qnnInterface, which is overwritten by every
        // model load and points at the CPU/GPU backend once such a model is loaded
        // (their deviceGetInfrastructure returns QNN_DEVICE_ERROR_UNSUPPORTED_FEATURE).
        // Invariant: sg_powerConfigIds non-empty => gs_htpInfra != nullptr.
        if (nullptr == gs_htpInfra) {
            gs_htpInfra = htpInfra;
        }
        for (uint32_t cfgId : m_powerConfigIds) {
            sg_powerConfigIds.insert(cfgId);
        }
        if (sg_perf_global && !sg_perf_profile_value.empty()) {
            if (boostPerformance(m_perfInfra, sg_perf_profile_value, m_powerConfigIds)) {
                QNN_INFO("Applied global perf profile '%s' to newly initialized context.\n",
                         sg_perf_profile_value.c_str());
            }
        }
    }

    return StatusCode::SUCCESS;
}

qnn_app::StatusCode qnn_app::QnnInferenceEngine::destroyPerformance() {
    if (!m_isPerformanceInitialized)
        return StatusCode::SUCCESS;

    StatusCode result = StatusCode::SUCCESS;
    std::lock_guard<std::mutex> lock(sg_perf_mutex);
    for (uint32_t cfgId : m_powerConfigIds) {
        const auto status = m_perfInfra.destroyPowerConfigId(cfgId);
        // Treat the opaque id as consumed regardless of backend status; retrying
        // an indeterminate native handle risks double release.
        sg_powerConfigIds.erase(cfgId);
        if (QNN_SUCCESS != status) {
            QNN_ERROR("Failure in destroyPowerConfigId() for contextId=%u", cfgId);
            result = StatusCode::FAILURE;
        }
    }
    // No HTP context is left in this process: drop the cached infrastructure. It was handed
    // out for a context that no longer exists, and nothing guarantees it outlives that
    // context (the shared device handle is only kept alive by AISW-149462, see freeDevice()).
    // Set/Rel return early while the ids are empty, and the next HTP context re-caches it in
    // initializePerformance, so an old pointer is never combined with a new context's ids.
    if (sg_powerConfigIds.empty()) {
        gs_htpInfra = nullptr;
    }
    m_powerConfigIds.clear();
    m_isPerformanceInitialized = false;
    return result;
}
