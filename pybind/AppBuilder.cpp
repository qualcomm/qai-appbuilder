//==============================================================================
//
// Copyright (c) 2023, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "AppBuilder.h"
#include "common.h"
#include "Lora.hpp"
#include <ostream>
#include <stdexcept>

ShareMemory::ShareMemory(const std::string& share_memory_name, const size_t share_memory_size) {
    m_share_memory_name = share_memory_name;
    m_share_memory_size = share_memory_size;
    g_LibAppBuilder.CreateShareMemory(share_memory_name, share_memory_size);
}

ShareMemory::~ShareMemory() {
    g_LibAppBuilder.DeleteShareMemory(m_share_memory_name);
}

QNNContext::QNNContext(const std::string& model_name,
                       const std::string& model_path, const std::string& backend_lib_path, const std::string& system_lib_path,
                       bool async, const std::string& input_data_type, const std::string& output_data_type, uint32_t deviceID, std::string coreIdsStr, const std::vector<std::string>& enable_graphs,
                       int32_t profiling_level) {
    m_model_name = model_name;

    dropInputMeta(model_name);  // a re-created model may have new metadata
    if (profiling_level < 0) {
        g_LibAppBuilder.ModelInitialize(model_name, model_path, backend_lib_path, system_lib_path, async, input_data_type, output_data_type, deviceID, coreIdsStr, enable_graphs);
    } else {
        std::vector<LoraAdapter> noAdapters;
        g_LibAppBuilder.ModelInitializeWithProfiling(model_name, model_path, backend_lib_path, system_lib_path, noAdapters, profiling_level,
                                                     async, input_data_type, output_data_type, deviceID, coreIdsStr, enable_graphs);
    }
}

QNNContext::QNNContext(const std::string& model_name, const std::string& proc_name,
                       const std::string& model_path, const std::string& backend_lib_path, const std::string& system_lib_path,
                       bool async, const std::string& input_data_type, const std::string& output_data_type, uint32_t deviceID, std::string coreIdsStr) {
    m_model_name = model_name;
    m_proc_name = proc_name;

    dropNativeInputMeta_P(model_name, proc_name);  // a re-created model/proc pair may have new metadata
    g_LibAppBuilder.ModelInitialize(model_name, proc_name, model_path, backend_lib_path, system_lib_path, async, input_data_type, output_data_type, deviceID, coreIdsStr);
}

QNNContext::QNNContext(const std::string& model_name,
                       const std::string& model_path, const std::string& backend_lib_path,
                       const std::string& system_lib_path, const std::vector<LoraAdapter>& lora_adapters,
                       bool async, const std::string& input_data_type, const std::string& output_data_type, uint32_t deviceID, std::string coreIdsStr, const std::vector<std::string>& enable_graphs,
                       int32_t profiling_level) {

    m_model_name = model_name;
    m_lora_adapters = lora_adapters;

    dropInputMeta(model_name);  // a re-created model may have new metadata
    if (profiling_level < 0) {
        g_LibAppBuilder.ModelInitialize(model_name, model_path, backend_lib_path, system_lib_path, m_lora_adapters, async, input_data_type, output_data_type, deviceID, coreIdsStr, enable_graphs);
    } else {
        g_LibAppBuilder.ModelInitializeWithProfiling(model_name, model_path, backend_lib_path, system_lib_path, m_lora_adapters, profiling_level,
                                                     async, input_data_type, output_data_type, deviceID, coreIdsStr, enable_graphs);
    }
}

// issue#24
std::vector<std::vector<size_t>> QNNContext::getInputShapes(size_t graphIdx){
    return g_LibAppBuilder.getInputShapes(m_model_name, graphIdx);
};

std::vector<std::string> QNNContext::getInputDataType(size_t graphIdx){
    return g_LibAppBuilder.getInputDataType(m_model_name, graphIdx);
};

std::vector<std::vector<size_t>> QNNContext::getOutputShapes(size_t graphIdx){
    return g_LibAppBuilder.getOutputShapes(m_model_name, graphIdx);
};

std::vector<std::string> QNNContext::getOutputDataType(size_t graphIdx){
    return g_LibAppBuilder.getOutputDataType(m_model_name, graphIdx);
};

std::string  QNNContext::getGraphName(size_t graphIdx){
    return g_LibAppBuilder.getGraphName(m_model_name, graphIdx);
};

std::vector<std::string> QNNContext::getInputName(size_t graphIdx){
    return g_LibAppBuilder.getInputName(m_model_name, graphIdx);
};

std::vector<std::string> QNNContext::getOutputName(size_t graphIdx){
    return g_LibAppBuilder.getOutputName(m_model_name, graphIdx);
};

std::vector<std::vector<size_t>> QNNContext::getInputShapes(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo = getModelInfo_P(m_model_name, proc_name,  "is");
    return m_moduleInfo.inputShapes;
};

std::vector<std::string> QNNContext::getInputDataType(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo  = getModelInfo_P(m_model_name, proc_name,  "id");
    return m_moduleInfo.inputDataType;
};

std::vector<std::vector<size_t>> QNNContext::getOutputShapes(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo  = getModelInfo_P(m_model_name, proc_name, "os");
    return m_moduleInfo.outputShapes;
};

std::vector<std::string> QNNContext::getOutputDataType(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo  = getModelInfo_P(m_model_name, proc_name,  "od");
    return m_moduleInfo.outputDataType;
};

std::string QNNContext::getGraphName(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo  = getModelInfo_P(m_model_name, proc_name,  "gn");
    return m_moduleInfo.graphName;
};

std::vector<std::string> QNNContext::getInputName(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo  = getModelInfo_P(m_model_name, proc_name,  "in");
    return m_moduleInfo.inputName;
};

std::vector<std::string> QNNContext::getOutputName(const std::string& proc_name){
    ::ModelInfo_t m_moduleInfo  = getModelInfo_P(m_model_name, proc_name,  "on");
    return m_moduleInfo.outputName;
};

uint64_t QNNContext::getProfilingEvent(uint32_t eventType){
    return g_LibAppBuilder.getProfilingEvent(m_model_name, eventType);
}

QNNContext::~QNNContext() {
    if (m_proc_name.empty()) {
        dropInputMeta(m_model_name);
        g_LibAppBuilder.ModelDestroy(m_model_name);
    } else {
        dropNativeInputMeta_P(m_model_name, m_proc_name);
        g_LibAppBuilder.ModelDestroy(m_model_name, m_proc_name);
    }
}


void QNNContext::recordTimings(const TimingRecord& rec) {
    std::lock_guard<std::mutex> lock(m_timings_mutex);
    // Calls can finish out of order: keep the one that started last.
    if (!m_has_timings || rec.request_id > m_last_timings.request_id) {
        m_last_timings = rec;
        m_has_timings = true;
    }
}

py::dict QNNContext::timingsToDict(const TimingRecord& rec) {
    const PyInferenceTimings& t = rec.t;
    const InferenceTimings& n = t.native;
    py::dict d;
    d["request_id"] = rec.request_id;
    d["ok"] = t.ok;
    d["mode"] = t.in_process ? "in_process" : "process";
    d["total_us"] = t.total_us;
    if (!t.in_process) {
        // Process-isolated call: only the wall time of the whole call is measured on this side.
        return d;
    }
    d["arg_prepare_us"] = t.arg_prepare_us;
    d["native_call_us"] = t.native_call_us;
    d["out_wrap_us"] = t.out_wrap_us;
    if (n.engine_valid) {
        d["input_prep_us"] = n.input_prep_us;
        d["execute_us"] = n.execute_us;
        d["output_post_us"] = n.output_post_us;
        d["engine_total_us"] = n.engine_total_us;
        // Everything not attributed above: engine check-out, locks, GIL hand-over, profile read-out.
        const uint64_t known = t.arg_prepare_us + n.input_prep_us + n.execute_us + n.output_post_us + t.out_wrap_us;
        d["other_us"] = t.total_us > known ? t.total_us - known : 0;
    }
    if (n.profile.valid) {
        auto put = [](py::dict& dst, const char* key, int64_t v) {
            if (v >= 0) dst[key] = v;  // -1: the backend did not report this event
        };
        py::dict qnn;
        put(qnn, "execute_us", n.profile.execute_us);
        put(qnn, "queue_wait_us", n.profile.queue_wait_us);
        put(qnn, "preprocess_us", n.profile.preprocess_us);
        put(qnn, "device_us", n.profile.device_us);
        put(qnn, "postprocess_us", n.profile.postprocess_us);
        py::dict htp;
        put(htp, "host_rpc_us", n.profile.htp_host_rpc_us);
        put(htp, "rpc_us", n.profile.htp_rpc_us);
        put(htp, "accel_us", n.profile.htp_accel_us);
        put(htp, "accel_excl_wait_us", n.profile.htp_accel_excl_wait_us);
        put(htp, "accel_cycles", n.profile.htp_accel_cycles);
        py::dict profile;
        profile["qnn"] = qnn;
        profile["htp"] = htp;
        profile["read_us"] = n.profile.read_us;
        d["profile"] = profile;
    }
    return d;
}

py::object QNNContext::GetLastTimings() {
    TimingRecord rec;
    {
        std::lock_guard<std::mutex> lock(m_timings_mutex);
        if (!m_has_timings) return py::none();
        rec = m_last_timings;
    }
    return timingsToDict(rec);
}

py::tuple QNNContext::InferenceTimed(const std::vector<py::array>& input, const std::string& perf_profile, size_t graphIndex, const std::string& input_data_type, const std::string& output_data_type, bool read_profile) {
    if (!m_proc_name.empty()) {
        throw std::runtime_error("this context runs its model in a separate process: use InferenceTimed(share_memory, input, ...)");
    }
    TimingRecord rec;
    rec.request_id = nextRequestId();
    rec.t.native.want_profile = read_profile;
    std::vector<py::array> out = inference_impl(m_model_name, input, perf_profile, graphIndex, input_data_type, output_data_type, &rec.t);
    recordTimings(rec);
    return py::make_tuple(py::cast(std::move(out)), timingsToDict(rec));
}

std::vector<py::array>
QNNContext::Inference(const std::vector<py::array>& input, const std::string& perf_profile, size_t graphIndex, const std::string& input_data_type, const std::string& output_data_type) {
    // The timing record costs a few clock reads and one small struct copy, so it is always kept. The
    // profile events are not read here (want_profile stays false): only InferenceTimed() asks for them.
    TimingRecord rec;
    rec.request_id = nextRequestId();
    std::vector<py::array> out = inference_impl(m_model_name, input, perf_profile, graphIndex, input_data_type, output_data_type, &rec.t);
    recordTimings(rec);
    return out;
}

std::vector<py::array>
QNNContext::inferenceSvc(const ShareMemory& share_memory, const std::vector<py::array>& input, const std::string& perf_profile, size_t graphIndex, const std::string& input_data_type, const std::string& output_data_type, TimingRecord& rec) {
    rec.request_id = nextRequestId();
    rec.t.in_process = false;
    const auto t0 = qai_timing::Clock::now();
    std::vector<py::array> out = inference_P(m_model_name, m_proc_name, share_memory.m_share_memory_name, input, perf_profile, graphIndex, input_data_type, output_data_type);
    rec.t.total_us = qai_timing::elapsedUs(t0, qai_timing::Clock::now());
    rec.t.ok = !out.empty();
    recordTimings(rec);
    return out;
}

std::vector<py::array>
QNNContext::Inference(const ShareMemory& share_memory, const std::vector<py::array>& input, const std::string& perf_profile, size_t graphIndex, const std::string& input_data_type, const std::string& output_data_type) {
    TimingRecord rec;
    return inferenceSvc(share_memory, input, perf_profile, graphIndex, input_data_type, output_data_type, rec);
}

py::tuple QNNContext::InferenceTimed(const ShareMemory& share_memory, const std::vector<py::array>& input, const std::string& perf_profile, size_t graphIndex, const std::string& input_data_type, const std::string& output_data_type) {
    TimingRecord rec;
    std::vector<py::array> out = inferenceSvc(share_memory, input, perf_profile, graphIndex, input_data_type, output_data_type, rec);
    return py::make_tuple(py::cast(std::move(out)), timingsToDict(rec));
}

std::string
QNNContext::InferenceAsync(const ShareMemory& share_memory, const std::vector<py::array>& input,
                           const std::string& perf_profile, size_t graphIndex,
                           const std::string& input_data_type, const std::string& output_data_type) {
    std::vector<uint8_t*> inputBuffers;
    std::vector<size_t>   inputSize;
    std::vector<py::array> keepAlive;
    const bool floatMode = isFloat32Request(input_data_type);

    // NATIVE mode: model input metadata (cached per model/proc) to validate input dtype/size. The Svc
    // metadata describes graph 0 only, so the inputs of other graphs are not validated.
    NativeInputMetaPtr inMeta = noInputMeta();
    if (!floatMode) {
        inMeta = getProcInputMeta(m_model_name, m_proc_name, graphIndex);
    }

    for (auto i = 0; i < (int)input.size(); i++) {
        if (floatMode) {
            py::array_t<float, py::array::c_style | py::array::forcecast> farr(input[i]);
            py::buffer_info buf = farr.request();
            keepAlive.push_back(py::array(farr));
            inputBuffers.push_back(reinterpret_cast<uint8_t*>(buf.ptr));
            inputSize.push_back(static_cast<size_t>(buf.size) * static_cast<size_t>(buf.itemsize));
        } else {
            py::array carr = py::array::ensure(input[i], py::array::c_style);
            if (!carr) throw std::runtime_error("Failed to ensure contiguous input array");
            validateNativeInput(m_model_name, static_cast<size_t>(i), carr, inMeta->dtypes, inMeta->shapes);
            py::buffer_info buf = carr.request();
            keepAlive.push_back(carr);
            inputBuffers.push_back(reinterpret_cast<uint8_t*>(buf.ptr));
            inputSize.push_back(static_cast<size_t>(buf.size) * static_cast<size_t>(buf.itemsize));
        }
    }

    std::string perf = perf_profile;
    std::string result;
    {
        py::gil_scoped_release release;
        result = g_LibAppBuilder.ModelInferenceAsync(
            m_model_name, m_proc_name, share_memory.m_share_memory_name,
            inputBuffers, inputSize, perf, graphIndex);
    }
    return result;
}

std::vector<py::array>
QNNContext::InferenceWait(const std::string& request_id, const ShareMemory& share_memory,
                          const std::string& output_data_type) {
    std::vector<uint8_t*> outputBuffers;
    std::vector<size_t>   outputSize;

    bool success;
    {
        py::gil_scoped_release release;
        success = g_LibAppBuilder.ModelWaitInference(
            request_id, m_proc_name, share_memory.m_share_memory_name,
            outputBuffers, outputSize);
    }

    if (!success) {
        QNN_ERR("InferenceWait failed for request_id: %s\n", request_id.c_str());
        return {};
    }

    const bool floatOutMode = isFloat32Request(output_data_type);
    std::vector<std::string> outDtypes  = g_LibAppBuilder.getOutputDataType(m_model_name, m_proc_name);
    std::vector<std::vector<size_t>> outShapes = g_LibAppBuilder.getOutputShapes(m_model_name, m_proc_name);

    std::vector<py::array> output;
    for (size_t i = 0; i < outputBuffers.size(); i++) {
        std::string dtypeStr = (i < outDtypes.size()) ? outDtypes[i] : std::string("uint8");
        const std::vector<size_t> shape = (i < outShapes.size()) ? outShapes[i] : std::vector<size_t>{};
        py::dtype dt = inferOutputNumpyDtype((i < outputSize.size()) ? outputSize[i] : 0, shape, dtypeStr, floatOutMode);

        size_t elemCount = 0;
        if (!shape.empty()) {
            elemCount = productDims(shape);
        } else {
            const size_t itemBytes = static_cast<size_t>(dt.itemsize());
            if (itemBytes > 0 && i < outputSize.size() && (outputSize[i] % itemBytes) == 0)
                elemCount = outputSize[i] / itemBytes;
            else if (i < outputSize.size()) {
                dt = py::dtype::of<uint8_t>();
                elemCount = outputSize[i];
            }
        }

        py::capsule free_data(outputBuffers[i], [](void* f) {});  // shared memory — don't free
        py::array result(dt,
                        { static_cast<py::ssize_t>(elemCount) },
                        { static_cast<py::ssize_t>(dt.itemsize()) },
                        outputBuffers[i], free_data);

        if (floatOutMode && !isNumpyFloat32Dtype(dt)) {
            py::array_t<float, py::array::c_style | py::array::forcecast> farr(result);
            output.push_back(py::array(farr));
        } else {
            output.push_back(result);
        }
    }
    return output;
}

bool QNNContext::ApplyBinaryUpdate(const std::vector<LoraAdapter>& lora_adapters) {
    return g_LibAppBuilder.ModelApplyBinaryUpdate(m_model_name, const_cast<std::vector<LoraAdapter>&>(lora_adapters));
}

PYBIND11_MODULE(appbuilder, m) {
    // Initialize all process-lifetime stores now, while normal module import
    // can report allocation failure and before Python registers atexit work.
    InitializeRuntimeLifecycleStores();
    m.doc() = R"pbdoc(
        Pybind11 AppBuilder Extension.
        -----------------------
        .. currentmodule:: qai_appbuilder
        .. autosummary::
            :toctree: _generate

            model_initialize
            model_inference
            model_destroy
            memory_create
            memory_delete
            set_log_level
            set_profiling_level
            set_perf_profile
            rel_perf_profile
            )pbdoc";

    m.attr("__name__") = "qai_appbuilder";
    m.attr("__version__") = APPBUILDER_VERSION;
    m.attr("__author__") = "quic-zhanweiw";
    m.attr("__license__") = "BSD-3-Clause";

    m.def("model_initialize", &initialize, "Initialize models.");
    m.def("model_initialize", &initialize_P, "Initialize models.");

    m.def("model_inference", &inference, "Inference models.");
    m.def("model_inference", &inference_P, "Inference models.");

    m.def("model_destroy", static_cast<int(*)(std::string)>(&destroy), "Destroy models.");
    m.def("model_destroy", &destroy_P, "Destroy models.");

    m.def("memory_create", &create_memory, "Create share memory.");
    m.def("memory_delete", &delete_memory, "Delete share memory.");
    m.def("set_log_level", &set_log_level, "Set QNN log level.");
    m.def("set_profiling_level", &set_profiling_level, "Set QNN profiling level.");
    m.def("set_perf_profile", &set_perf_profile, "Set HTP perf profile.");
    m.def("rel_perf_profile", &rel_perf_profile, "Release HTP perf profile.");

    // Output buffer pool used by model_inference() (see QNN_OutputPoolAlloc() in LibAppBuilder.hpp).
    m.def("output_pool_trim", []() { QNN_OutputPoolTrim(); },
          "Free all idle blocks held by the output buffer pool.");
    m.def("output_pool_set_limit_mb", [](size_t mb) { return QNN_OutputPoolSetLimitMB(mb); }, py::arg("mb"),
          "Set the output buffer pool idle limit in MB (0 disables pooling). Returns the previous limit.");
    m.def("output_pool_get_limit_mb", []() { return QNN_OutputPoolGetLimitMB(); },
          "Get the output buffer pool idle limit in MB.");
    m.def("output_pool_get_idle_bytes", []() { return QNN_OutputPoolGetIdleBytes(); },
          "Get the number of bytes currently held idle by the output buffer pool.");


    py::class_<ShareMemory>(m, "ShareMemory")
        .def(py::init<const std::string&, const size_t>());

#if defined(APPBUILDER_ENABLE_TFLITE) || defined(APPBUILDER_ENABLE_TFLITE_CPU)
    py::class_<TFLiteQnnContext>(m, "TFLiteQnnContext")
        .def(py::init<const std::string&, const std::string&, const std::string&>(),
             py::arg("model_name"), py::arg("model_path"), py::arg("backend_lib_path") = "")
        .def("Inference", &TFLiteQnnContext::Inference, py::arg("input"), py::arg("graphIndex") = 0)
        .def("getInputShapes", &TFLiteQnnContext::getInputShapes, py::arg("graphIdx") = 0)
        .def("getOutputShapes", &TFLiteQnnContext::getOutputShapes, py::arg("graphIdx") = 0)
        .def("getInputDataType", &TFLiteQnnContext::getInputDataType, py::arg("graphIdx") = 0)
        .def("getOutputDataType", &TFLiteQnnContext::getOutputDataType, py::arg("graphIdx") = 0)
        .def("getInputName", &TFLiteQnnContext::getInputName, py::arg("graphIdx") = 0)
        .def("getOutputName", &TFLiteQnnContext::getOutputName, py::arg("graphIdx") = 0)
        .def("getGraphName", &TFLiteQnnContext::getGraphName, py::arg("graphIdx") = 0)
        .def("getProfilingEvent", &TFLiteQnnContext::getProfilingEvent)
        .def("getProviderMode", &TFLiteQnnContext::getProviderMode)
        .def("release", &TFLiteQnnContext::release);
#endif

#ifdef APPBUILDER_ENABLE_TFLITE_CPU
    py::class_<TFLiteCpuContext, TFLiteQnnContext>(m, "TFLiteCpuContext")
        .def(py::init<const std::string&, const std::string&, int>(),
             py::arg("model_name"), py::arg("model_path"), py::arg("num_threads") = 1)
        .def("Inference", &TFLiteCpuContext::Inference, py::arg("input"), py::arg("graphIndex") = 0)
        .def("getInputShapes", &TFLiteCpuContext::getInputShapes, py::arg("graphIdx") = 0)
        .def("getOutputShapes", &TFLiteCpuContext::getOutputShapes, py::arg("graphIdx") = 0)
        .def("getInputDataType", &TFLiteCpuContext::getInputDataType, py::arg("graphIdx") = 0)
        .def("getOutputDataType", &TFLiteCpuContext::getOutputDataType, py::arg("graphIdx") = 0)
        .def("getInputName", &TFLiteCpuContext::getInputName, py::arg("graphIdx") = 0)
        .def("getOutputName", &TFLiteCpuContext::getOutputName, py::arg("graphIdx") = 0)
        .def("getGraphName", &TFLiteCpuContext::getGraphName, py::arg("graphIdx") = 0)
        .def("getProfilingEvent", &TFLiteCpuContext::getProfilingEvent)
        .def("getProviderMode", &TFLiteCpuContext::getProviderMode)
        .def("release", &TFLiteCpuContext::release);
#endif

#if defined(APPBUILDER_ENABLE_EXECUTORCH)
    py::class_<ExecuTorchContext>(m, "ExecuTorchContext")
        .def(py::init<const std::string&, const std::string&, const std::string&>(),
             py::arg("model_name"), py::arg("model_path"), py::arg("backend_lib_path") = "")
        .def("Inference", &ExecuTorchContext::Inference, py::arg("input"), py::arg("graphIndex") = 0)
        .def("getInputShapes", &ExecuTorchContext::getInputShapes, py::arg("graphIdx") = 0)
        .def("getOutputShapes", &ExecuTorchContext::getOutputShapes, py::arg("graphIdx") = 0)
        .def("getInputDataType", &ExecuTorchContext::getInputDataType, py::arg("graphIdx") = 0)
        .def("getOutputDataType", &ExecuTorchContext::getOutputDataType, py::arg("graphIdx") = 0)
        .def("getInputName", &ExecuTorchContext::getInputName, py::arg("graphIdx") = 0)
        .def("getOutputName", &ExecuTorchContext::getOutputName, py::arg("graphIdx") = 0)
        .def("getGraphName", &ExecuTorchContext::getGraphName, py::arg("graphIdx") = 0)
        .def("getProfilingEvent", &ExecuTorchContext::getProfilingEvent)
        .def("getProviderMode", &ExecuTorchContext::getProviderMode)
        .def("release", &ExecuTorchContext::release);
#endif

    py::class_<QNNContext>(m, "QNNContext")
        .def(py::init<const std::string&, const std::string&, const std::string&, const std::string&, bool, const std::string&, const std::string&, uint32_t, std::string, const std::vector<std::string>&>())
        .def(py::init<const std::string&, const std::string&, const std::string&, const std::string&, const std::vector<LoraAdapter>&, bool, const std::string&, const std::string&, uint32_t, std::string, const std::vector<std::string>&>())
        // The same two in-process constructors with a trailing per-context profiling level (int).
        .def(py::init<const std::string&, const std::string&, const std::string&, const std::string&, bool, const std::string&, const std::string&, uint32_t, std::string, const std::vector<std::string>&, int32_t>())
        .def(py::init<const std::string&, const std::string&, const std::string&, const std::string&, const std::vector<LoraAdapter>&, bool, const std::string&, const std::string&, uint32_t, std::string, const std::vector<std::string>&, int32_t>())
        .def(py::init<const std::string&, const std::string&, const std::string&, const std::string&, const std::string&, bool, const std::string&, const std::string&, uint32_t, std::string>())
        .def("Inference", py::overload_cast<const std::vector<py::array>&, const std::string&, size_t, const std::string&, const std::string&>(&QNNContext::Inference))
        .def("Inference", py::overload_cast<const ShareMemory&, const std::vector<py::array>&, const std::string&, size_t, const std::string&, const std::string&>(&QNNContext::Inference))
        .def("InferenceAsync", &QNNContext::InferenceAsync,
             py::arg("share_memory"), py::arg("input"),
             py::arg("perf_profile") = "default", py::arg("graphIndex") = 0,
             py::arg("input_data_type") = "float", py::arg("output_data_type") = "float")
        .def("InferenceWait", &QNNContext::InferenceWait,
             py::arg("request_id"), py::arg("share_memory"),
             py::arg("output_data_type") = "float")
        .def("ApplyBinaryUpdate", &QNNContext::ApplyBinaryUpdate, "Apply Lora binary update")
        .def("getInputShapes", py::overload_cast<size_t>(&QNNContext::getInputShapes),
             py::arg("graphIdx") = 0)
        .def("getInputDataType", py::overload_cast<size_t>(&QNNContext::getInputDataType),
             py::arg("graphIdx") = 0)
        .def("getOutputShapes", py::overload_cast<size_t>(&QNNContext::getOutputShapes),
             py::arg("graphIdx") = 0)
        .def("getOutputDataType", py::overload_cast<size_t>(&QNNContext::getOutputDataType),
             py::arg("graphIdx") = 0)
        .def("getInputName", py::overload_cast<size_t>(&QNNContext::getInputName),
             py::arg("graphIdx") = 0)
        .def("getOutputName", py::overload_cast<size_t>(&QNNContext::getOutputName),
             py::arg("graphIdx") = 0)
        .def("getGraphName", py::overload_cast<size_t>(&QNNContext::getGraphName),
             py::arg("graphIdx") = 0)
        .def("getInputShapes", py::overload_cast<const std::string&>(&QNNContext::getInputShapes))
        .def("getInputDataType", py::overload_cast<const std::string&>(&QNNContext::getInputDataType))
        .def("getOutputDataType", py::overload_cast<const std::string&>(&QNNContext::getOutputDataType))
        .def("getOutputShapes", py::overload_cast<const std::string&>(&QNNContext::getOutputShapes))
        .def("getInputName", py::overload_cast<const std::string&>(&QNNContext::getInputName))
        .def("getOutputName", py::overload_cast<const std::string&>(&QNNContext::getOutputName))
        .def("getGraphName", py::overload_cast<const std::string&>(&QNNContext::getGraphName))
        .def("getProfilingEvent", py::overload_cast<uint32_t>(&QNNContext::getProfilingEvent))
        .def("InferenceTimed", py::overload_cast<const std::vector<py::array>&, const std::string&, size_t, const std::string&, const std::string&, bool>(&QNNContext::InferenceTimed),
             py::arg("input"), py::arg("perf_profile") = "default", py::arg("graphIndex") = 0,
             py::arg("input_data_type") = "float", py::arg("output_data_type") = "float", py::arg("read_profile") = true,
             "Inference() that also returns (outputs, timings) of exactly this call; read_profile: also read the QNN profile events (profiling on only).")
        .def("InferenceTimed", py::overload_cast<const ShareMemory&, const std::vector<py::array>&, const std::string&, size_t, const std::string&, const std::string&>(&QNNContext::InferenceTimed),
             py::arg("share_memory"), py::arg("input"), py::arg("perf_profile") = "default", py::arg("graphIndex") = 0,
             py::arg("input_data_type") = "float", py::arg("output_data_type") = "float",
             "Inference(share_memory, ...) of a process-isolated context that also returns (outputs, timings) of exactly this call.")
        .def("GetLastTimings", &QNNContext::GetLastTimings,
             "Timing snapshot (dict) of the most recently finished Inference(), or None. For one calling thread; use InferenceTimed() with several.");

    py::class_<LoraAdapter>(m, "LoraAdapter")
        .def(py::init<const std::string &, const std::vector<std::string> &>());

    // Explicit shutdown API for applications and tests. A shutdown attempted
    // from an active runtime operation cannot safely wait for itself.
    m.def("_shutdown_all_models", []() {
        const auto result = ShutdownAllModels();
        if (result == ShutdownAllModelsStatus::InActiveOperation) {
            throw std::runtime_error("_shutdown_all_models cannot run inside an active AppBuilder operation");
        }
        if (result == ShutdownAllModelsStatus::Failed) {
            throw std::runtime_error("_shutdown_all_models failed while destroying one or more QNN engines");
        }
    }, "Destroy all remaining QNN engines. Idempotent.");

    // Python atexit is best-effort only: it never throws during interpreter
    // finalization, and all lifecycle stores were initialized above.
    auto atexit_mod = py::module_::import("atexit");
    atexit_mod.attr("register")(py::cpp_function([]() noexcept {
        (void)ShutdownAllModels();
    }));
}

