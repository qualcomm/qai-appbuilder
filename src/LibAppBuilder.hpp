//==============================================================================
//
// Copyright (c) 2023, Qualcomm Innovation Center, Inc. All rights reserved.
// 
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================
#pragma once
#include <sstream>
#include <iostream>
#include <memory>
#include <string>
#include <vector>
#include <chrono>
#include "Lora.hpp"
#include "InferenceTimings.hpp"

/////////////////////////////////////////////////////////////////////////////
/// Sync log time with 'QAIAppSvc.exe' processes. For AppBuilder library internal use.
/////////////////////////////////////////////////////////////////////////////
extern "C" LIBAPPBUILDER_API void SetProcInfo(std::string proc_name, uint64_t epoch);


/////////////////////////////////////////////////////////////////////////////
/// Log print.
/////////////////////////////////////////////////////////////////////////////
extern "C" LIBAPPBUILDER_API void QNN_ERR(const char* fmt, ...);
extern "C" LIBAPPBUILDER_API void QNN_WAR(const char* fmt, ...);
extern "C" LIBAPPBUILDER_API void QNN_INF(const char* fmt, ...);
extern "C" LIBAPPBUILDER_API void QNN_VEB(const char* fmt, ...);
extern "C" LIBAPPBUILDER_API void QNN_DBG(const char* fmt, ...);

/////////////////////////////////////////////////////////////////////////////
/// Output buffer pool (used by ModelInferencePooled()).
///
/// Large output buffers returned by inference are malloc'd, filled and later free()'d by the
/// consumer. For tens-of-MB outputs the OS page-fault / decommit cost of that cycle is a
/// significant part of the post-execute time, so blocks can be recycled instead.
///
/// Who uses it:
///   - The Python API (QNNContext.Inference() -> appbuilder.model_inference()) uses the pool
///     BY DEFAULT. C++ callers of LibAppBuilder::ModelInference() are unaffected (plain malloc,
///     caller free()s); only ModelInferencePooled() / QNN_OutputPoolAlloc() opt in.
///
/// Memory cost: up to the idle limit (default 256 MB) of released output blocks may stay
/// allocated in the process for reuse after the arrays are gone. Only blocks >= 256 KB are pooled.
/// Idle blocks are released by QNN_OutputPoolTrim(), when the limit is lowered, and whenever a
/// model is destroyed.
///
/// Configuration:
///   - env QAI_APPBUILDER_OUTPUT_POOL_MB, read once on first use (default 256, 0 = disabled,
///     clamped to 65536 MB);
///   - QNN_OutputPoolSetLimitMB() at runtime (Python: OutputPool.SetLimitMB()).
///
/// Ownership rules:
///   - Return buffers from ModelInferencePooled() / QNN_OutputPoolAlloc() with
///     QNN_OutputPoolRelease() so they can be recycled.
///   - Pool blocks are plain malloc() memory, so direct free() is memory-safe as well; it only
///     skips recycling (QNN_OutputPoolRelease() validates the block size before recycling a
///     tracked address, so a stale entry left by free() can never cause an over-sized reuse).
///   - QNN_OutputPoolRelease() also accepts any other malloc'd pointer (it simply frees it).
///   - Never release the same pointer twice, by either function.
/////////////////////////////////////////////////////////////////////////////
extern "C" LIBAPPBUILDER_API void*  QNN_OutputPoolAlloc(size_t size);
extern "C" LIBAPPBUILDER_API void   QNN_OutputPoolRelease(void* ptr);
extern "C" LIBAPPBUILDER_API void   QNN_OutputPoolTrim();
// Set the idle-size limit in MB (0 disables pooling; idle blocks above the new limit are freed).
// Returns the previous limit in MB.
extern "C" LIBAPPBUILDER_API size_t QNN_OutputPoolSetLimitMB(size_t mb);
extern "C" LIBAPPBUILDER_API size_t QNN_OutputPoolGetLimitMB();
// Bytes currently held idle by the pool (allocated, not owned by any caller).
extern "C" LIBAPPBUILDER_API size_t QNN_OutputPoolGetIdleBytes();
extern "C" LIBAPPBUILDER_API bool SetLogLevel(int32_t log_level, const std::string log_path = "None");
// Process-wide QNN profiling level (0 off, 1 basic, 2 detailed) of the models loaded after this call
// without a level of their own (see LibAppBuilder::ModelInitializeWithProfiling()).
extern "C" LIBAPPBUILDER_API bool SetProfilingLevel(int32_t profiling_level);
extern "C" LIBAPPBUILDER_API bool SetPerfProfileGlobal(const std::string& perf_profile);
extern "C" LIBAPPBUILDER_API bool RelPerfProfileGlobal();

struct ModelInfo_t {
    std::vector<std::vector<size_t>> inputShapes;
    std::vector<std::string>  inputDataType;
    std::vector<std::vector<size_t>> outputShapes;
    std::vector<std::string> outputDataType;
    std::vector<std::string>  inputName;
    std::vector<std::string>  outputName;
    std::string graphName;
};

struct MultiCoreDeviceConfig_t {
  uint32_t deviceId{0};
  std::vector<uint32_t> coreIdVec{};
  const uint32_t coreType{0}; /* default to QNN_HTP_CORE_TYPE_NSP */
};
/////////////////////////////////////////////////////////////////////////////
/// Class LibAppBuilder declaration.
/////////////////////////////////////////////////////////////////////////////
class LIBAPPBUILDER_API LibAppBuilder
{
public:
    bool ModelInitialize(const std::string& model_name, const std::string& model_path,
                               const std::string& backend_lib_path, const std::string& system_lib_path,
                               bool async = false, const std::string& input_data_type="float", const std::string& output_data_type="float", uint32_t deviceID=0, std::string coreIdsStr="", const std::vector<std::string>& enable_graphs={});
    bool ModelInitialize(const std::string& model_name, const std::string& proc_name, const std::string& model_path,
                               const std::string& backend_lib_path, const std::string& system_lib_path,
                               bool async = false, const std::string& input_data_type="float", const std::string& output_data_type="float", uint32_t deviceID=0, std::string coreIdsStr="");

    bool ModelInitialize(const std::string& model_name, const std::string& model_path,
                         const std::string& backend_lib_path, const std::string& system_lib_path,
                         std::vector<LoraAdapter>& lora_adapters,
                         bool async = false, const std::string& input_data_type="float", const std::string& output_data_type="float", uint32_t deviceID=0, std::string coreIdsStr="", const std::vector<std::string>& enable_graphs={});

    // Same as the in-process ModelInitialize() above (pass an empty 'lora_adapters' for a model without
    // LoRA), with a QNN profiling level for this model only: 0 off, 1 basic, 2 detailed, -1 the
    // process-wide level of SetProfilingLevel(). The process-wide level is neither changed nor needed,
    // so models loaded at the same time by several threads cannot pick up each other's level.
    bool ModelInitializeWithProfiling(const std::string& model_name, const std::string& model_path,
                                      const std::string& backend_lib_path, const std::string& system_lib_path,
                                      std::vector<LoraAdapter>& lora_adapters, int32_t profiling_level,
                                      bool async = false, const std::string& input_data_type="float", const std::string& output_data_type="float",
                                      uint32_t deviceID=0, std::string coreIdsStr="", const std::vector<std::string>& enable_graphs={});

    bool ModelInference(std::string model_name, std::vector<uint8_t*>& inputBuffers, 
                        std::vector<uint8_t*>& outputBuffers, std::vector<size_t>& outputSize,
                        std::string& perfProfile, size_t graphIndex = 0, size_t share_memory_size = 0);
    // Same as the local ModelInference() above, but output buffers are taken from the output
    // buffer pool. Hand every returned buffer back with QNN_OutputPoolRelease() so it can be
    // recycled (free() is safe too, but defeats the pool). On failure no buffers are returned.
    bool ModelInferencePooled(std::string model_name, std::vector<uint8_t*>& inputBuffers,
                              std::vector<uint8_t*>& outputBuffers, std::vector<size_t>& outputSize,
                              std::string& perfProfile, size_t graphIndex = 0);
    // Same as above, and also reports where the time of this call went (see InferenceTimings.hpp).
    // 'timings' is an OUT parameter owned by the caller (may be nullptr); it describes exactly this
    // call, so concurrent callers never see each other's numbers.
    bool ModelInferencePooled(std::string model_name, std::vector<uint8_t*>& inputBuffers,
                              std::vector<uint8_t*>& outputBuffers, std::vector<size_t>& outputSize,
                              std::string& perfProfile, size_t graphIndex, InferenceTimings* timings);
    bool ModelInference(std::string model_name, std::string proc_name, std::string share_memory_name,
                        std::vector<uint8_t*>& inputBuffers, std::vector<size_t>& inputSize,
                        std::vector<uint8_t*>& outputBuffers, std::vector<size_t>& outputSize,
                        std::string& perfProfile, size_t graphIndex = 0);

    // Async cross-process inference: send inputs and return immediately with a
    // request_id.  Call ModelWaitInference() later to collect the outputs.
    std::string ModelInferenceAsync(std::string model_name, std::string proc_name,
                                    std::string share_memory_name,
                                    std::vector<uint8_t*>& inputBuffers,
                                    std::vector<size_t>& inputSize,
                                    std::string& perfProfile, size_t graphIndex = 0);

    bool ModelWaitInference(const std::string& request_id,
                            const std::string& proc_name,
                            const std::string& share_memory_name,
                            std::vector<uint8_t*>& outputBuffers,
                            std::vector<size_t>& outputSize);

    bool ModelApplyBinaryUpdate(const std::string model_name, std::vector<LoraAdapter>& lora_adapters);

    bool ModelDestroy(std::string model_name);
    bool ModelDestroy(std::string model_name, std::string proc_name);

    bool CreateShareMemory(std::string share_memory_name, size_t share_memory_size);
    bool DeleteShareMemory(std::string share_memory_name);

    std::vector<std::vector<size_t>> getInputShapes(std::string model_name, size_t graphIdx = 0);
    std::vector<std::string> getInputDataType(std::string model_name, size_t graphIdx = 0);
    std::vector<std::string> getOutputDataType(std::string model_name, size_t graphIdx = 0);
    std::vector<std::vector<size_t>> getOutputShapes(std::string model_name, size_t graphIdx = 0);
    std::string getGraphName(std::string model_name, size_t graphIdx = 0);
    std::vector<std::string> getInputName(std::string model_name, size_t graphIdx = 0);
    std::vector<std::string> getOutputName(std::string model_name, size_t graphIdx = 0);

    std::vector<std::vector<size_t>> getInputShapes(std::string model_name, std::string proc_name);
    std::vector<std::string> getInputDataType(std::string model_name, std::string proc_name);
    std::vector<std::string> getOutputDataType(std::string model_name, std::string proc_name);
    std::vector<std::vector<size_t>> getOutputShapes(std::string model_name, std::string proc_name);
    std::string getGraphName(std::string model_name, std::string proc_name);
    std::vector<std::string> getInputName(std::string model_name, std::string proc_name);
    std::vector<std::string> getOutputName(std::string model_name, std::string proc_name);                                                      

    ModelInfo_t getModelInfo(std::string model_name, std::string input);
    ModelInfo_t getModelInfo(std::string model_name, std::string proc_name, std::string input);
    ModelInfo_t getModelInfoExt(std::string model_name, std::string input);  
    uint64_t getProfilingEvent(std::string model_name, uint32_t eventType);

    std::vector<std::vector<size_t>> m_inputShapes;
    std::vector<std::string> m_inputDataType;
    std::vector<std::vector<size_t>> m_outputShapes;
    std::vector<std::string> m_outputDataType;
    std::string m_graphName;
    std::vector<std::string> m_inputName;
    std::vector<std::string> m_outputName;
};

/////////////////////////////////////////////////////////////////////////////
/// Process-exit safety: drain all QNN engines before DLL/CRT teardown.
/// A shutdown requested by a thread inside a guarded operation returns
/// InActiveOperation rather than waiting for itself.
/////////////////////////////////////////////////////////////////////////////
enum class ShutdownAllModelsStatus {
    Completed,
    InActiveOperation,
    Failed,
};

/// Initialize process-lifetime lifecycle stores during normal startup. This
/// must run before any atexit or shutdown callback can execute.
LIBAPPBUILDER_API void InitializeRuntimeLifecycleStores();

extern "C" LIBAPPBUILDER_API ShutdownAllModelsStatus ShutdownAllModels() noexcept;

/////////////////////////////////////////////////////////////////////////////
/// Class TimerHelper declaration.
/////////////////////////////////////////////////////////////////////////////
#ifdef _WIN32
#pragma warning(disable:4251)
#endif
class LIBAPPBUILDER_API TimerHelper
{
public:
    TimerHelper() {
        Reset();
    }

    void Reset() {
        time_start = std::chrono::steady_clock::now();
    }

    void Print(std::string message) {
        time_now = std::chrono::steady_clock::now();
        double dr_ms = std::chrono::duration<double, std::milli>(time_now - time_start).count();
        QNN_WAR("Time: %s %.2f\n", message.c_str(), dr_ms);
    }

    void Print(std::string message, bool reset) {
        Print(message);
        if (reset) {
            Reset();
        }
    }

private:
    std::chrono::steady_clock::time_point time_start;
    std::chrono::steady_clock::time_point time_now;
};

