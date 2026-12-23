// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
// Engine-level tests run by tests/test_zero_copy_io.py. They need no device, QNN library or model:
// the graph comes in through composeGraphs(), as from a model library, and graphExecute() is a fake
// backend doing what QnnGraph_execute() may do (QnnGraph.h): change the dimensions (dynamic output
// shapes) and the data type of an output, and fill up to clientBuf.dataSize bytes of the buffer
// bound to an output tensor.
//
//   zero_copy_io_engine_test dynamic-output   outputs whose shape changes from call to call
//   zero_copy_io_engine_test timings          per-call InferenceTimings and the QNN profile event walk
//
// The engine reads QAI_APPBUILDER_ZERO_COPY_IO once per process ("0" selects the copying path), so
// the pytest wrapper runs every configuration in its own process. Exit code 0: all checks passed.

#include <algorithm>
#include <cctype>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <chrono>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#if defined(_WIN32) || defined(__linux__)
#include <malloc.h>  // _msize() / malloc_usable_size()
#endif

#include "Logger.hpp"
#include "QnnInferenceEngine.hpp"
#include "QnnTypeMacros.hpp"

using namespace qnn::tools;
using iotensor::OutputDataType;
using qnn_app::QnnInferenceEngine;

namespace {

// -------------------------------------------------------------------------------------------------
// Reporting and helpers
// -------------------------------------------------------------------------------------------------
int g_failures = 0;

void fail(const char* fmt, ...) {
  ++g_failures;
  std::printf("FAIL: ");
  va_list args;
  va_start(args, fmt);
  std::vprintf(fmt, args);
  va_end(args);
  std::printf("\n");
}

// Usable size of a malloc() block; 0 when the platform cannot tell (the size checks are skipped).
size_t blockSize(const void* p) {
#if defined(_WIN32)
  return p ? _msize(const_cast<void*>(p)) : 0;
#elif defined(__linux__)
  return p ? malloc_usable_size(const_cast<void*>(p)) : 0;
#else
  (void)p;
  return 0;
#endif
}

// Same rule as zeroCopyIoEnabled() in QnnInferenceEngine.cpp.
bool zeroCopyRequested() {
  const char* env = std::getenv("QAI_APPBUILDER_ZERO_COPY_IO");
  if (env == nullptr) return true;
  std::string value(env);
  for (auto& c : value) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return !(value == "0" || value == "off" || value == "false" || value == "no");
}

// Values the caller feeds in and the backend produces: element i of input/output k in call 'call'.
float inputValue(size_t call, size_t k, size_t i) {
  return static_cast<float>(call * 100 + k * 10 + i) + 0.5f;
}
float outputF32(size_t call, size_t k, size_t i) {
  return static_cast<float>(call * 1000 + k * 500 + i);
}
uint8_t outputU8(size_t call, size_t k, size_t i) {
  return static_cast<uint8_t>((call * 37 + k * 11 + i) % 251);
}

// -------------------------------------------------------------------------------------------------
// The model: one graph described by TensorSpecs, handed to the engine by composeGraphs()
// -------------------------------------------------------------------------------------------------
struct TensorSpec {
  const char* name;
  Qnn_DataType_t dataType;
  std::vector<uint32_t> dims;  // empty: rank 0 (scalar)
  bool dynamicLastDim;         // the backend sets the last dimension on every execution
};

struct ModelSpec {
  std::vector<TensorSpec> inputs;
  std::vector<TensorSpec> outputs;
};

const ModelSpec* g_model = nullptr;  // the model fakeComposeGraphs() hands out

char* mallocString(const char* s) {
  const size_t n = std::strlen(s) + 1;
  char* p = static_cast<char*>(std::malloc(n));
  std::memcpy(p, s, n);
  return p;
}

// A tensor as a model library describes it: everything malloc()ed, as freeQnnTensor() expects.
Qnn_Tensor_t makeTensor(const TensorSpec& spec, uint32_t id, Qnn_TensorType_t type) {
  Qnn_Tensor_t t = QNN_TENSOR_INIT;
  t.version      = QNN_TENSOR_VERSION_2;
  t.v2           = QNN_TENSOR_V2_INIT;
  t.v2.id        = id;
  t.v2.name      = mallocString(spec.name);
  t.v2.type      = type;
  t.v2.dataType  = spec.dataType;
  t.v2.memType   = QNN_TENSORMEMTYPE_RAW;
  t.v2.rank      = static_cast<uint32_t>(spec.dims.size());
  if (!spec.dims.empty()) {
    t.v2.dimensions = static_cast<uint32_t*>(std::malloc(spec.dims.size() * sizeof(uint32_t)));
    std::memcpy(t.v2.dimensions, spec.dims.data(), spec.dims.size() * sizeof(uint32_t));
    if (spec.dynamicLastDim) {
      t.v2.isDynamicDimensions = static_cast<uint8_t*>(std::calloc(spec.dims.size(), 1));
      t.v2.isDynamicDimensions[spec.dims.size() - 1] = 1;
    }
  }
  // Scale 1, offset 0 on every tensor: a quantized value converts to the same float value, also for
  // an output whose data type the backend changes.
  t.v2.quantizeParams.encodingDefinition            = QNN_DEFINITION_DEFINED;
  t.v2.quantizeParams.quantizationEncoding          = QNN_QUANTIZATION_ENCODING_SCALE_OFFSET;
  t.v2.quantizeParams.scaleOffsetEncoding.scale     = 1.0f;
  t.v2.quantizeParams.scaleOffsetEncoding.offset    = 0;
  return t;
}

qnn_wrapper_api::ModelError_t fakeComposeGraphs(Qnn_BackendHandle_t, QNN_INTERFACE_VER_TYPE,
                                                Qnn_ContextHandle_t,
                                                const qnn_wrapper_api::GraphConfigInfo_t**,
                                                const uint32_t,
                                                qnn_wrapper_api::GraphInfo_t*** graphsInfo,
                                                uint32_t* graphsCount, bool, QnnLog_Callback_t,
                                                QnnLog_Level_t) {
  // Laid out like a model library does it: qnn_wrapper_api::freeGraphsInfo() frees it at teardown.
  auto* graph = static_cast<qnn_wrapper_api::GraphInfo_t*>(std::calloc(1, sizeof(qnn_wrapper_api::GraphInfo_t)));
  auto** list = static_cast<qnn_wrapper_api::GraphInfo_t**>(std::calloc(1, sizeof(qnn_wrapper_api::GraphInfo_t*)));
  graph->graph     = reinterpret_cast<Qnn_GraphHandle_t>(static_cast<uintptr_t>(1));  // opaque
  graph->graphName = mallocString("graph0");
  uint32_t id = 0;
  graph->numInputTensors = static_cast<uint32_t>(g_model->inputs.size());
  graph->inputTensors    = static_cast<Qnn_Tensor_t*>(std::calloc(graph->numInputTensors, sizeof(Qnn_Tensor_t)));
  for (uint32_t i = 0; i < graph->numInputTensors; i++) {
    graph->inputTensors[i] = makeTensor(g_model->inputs[i], id++, QNN_TENSOR_TYPE_APP_WRITE);
  }
  graph->numOutputTensors = static_cast<uint32_t>(g_model->outputs.size());
  graph->outputTensors    = static_cast<Qnn_Tensor_t*>(std::calloc(graph->numOutputTensors, sizeof(Qnn_Tensor_t)));
  for (uint32_t i = 0; i < graph->numOutputTensors; i++) {
    graph->outputTensors[i] = makeTensor(g_model->outputs[i], id++, QNN_TENSOR_TYPE_APP_READ);
  }
  list[0]      = graph;
  *graphsInfo  = list;
  *graphsCount = 1;
  return qnn_wrapper_api::MODEL_NO_ERROR;
}

// -------------------------------------------------------------------------------------------------
// The fake backend
// -------------------------------------------------------------------------------------------------
struct Backend {
  std::vector<uint32_t> produced;               // per call: last dimension of the dynamic outputs
  std::vector<Qnn_DataType_t> output0TypeAfter;  // per call: data type of output 0 after the call
                                                 // (QNN_DATATYPE_UNDEFINED or missing: unchanged)
  size_t calls = 0;
  std::vector<const void*> outputData;           // buffer each output was written to (last call)
  unsigned executeDelayUs = 0;                   // graphExecute() takes at least this long
  bool failExecute = false;                      // graphExecute() reports an error
};
Backend g_backend;

size_t elementCount(const Qnn_Tensor_t& t) {
  size_t n = 1;
  const uint32_t rank = QNN_TENSOR_GET_RANK(t);
  const uint32_t* dims = QNN_TENSOR_GET_DIMENSIONS(t);
  for (uint32_t r = 0; r < rank; r++) n *= dims[r];
  return n;
}

Qnn_ErrorHandle_t fakeGraphExecute(Qnn_GraphHandle_t, const Qnn_Tensor_t* inputs, uint32_t numInputs,
                                   Qnn_Tensor_t* outputs, uint32_t numOutputs, Qnn_ProfileHandle_t,
                                   Qnn_SignalHandle_t) {
  if (g_backend.calls >= g_backend.produced.size()) {
    fail("graphExecute() called more often than expected");
    return QNN_GRAPH_ERROR_GENERAL;
  }
  const size_t call = g_backend.calls++;
  if (g_backend.executeDelayUs != 0) {
    std::this_thread::sleep_for(std::chrono::microseconds(g_backend.executeDelayUs));
  }
  if (g_backend.failExecute) return QNN_GRAPH_ERROR_GENERAL;

  // Inputs: what the caller passed for this call (bound in place or copied by the engine).
  for (uint32_t k = 0; k < numInputs; k++) {
    const Qnn_ClientBuffer_t cb = QNN_TENSOR_GET_CLIENT_BUF(inputs[k]);
    const size_t n = elementCount(inputs[k]);
    if (cb.data == nullptr || cb.dataSize < n * sizeof(float)) {
      fail("call %zu, input %u: no buffer of %zu bytes bound (dataSize %u)", call, k, n * sizeof(float), cb.dataSize);
      continue;
    }
    const float* v = static_cast<const float*>(cb.data);
    for (size_t i = 0; i < n; i++) {
      if (v[i] != inputValue(call, k, i)) {
        fail("call %zu, input %u, element %zu: %g, expected %g", call, k, i, v[i], inputValue(call, k, i));
        break;
      }
    }
  }

  // Outputs: this call's result, written into whatever buffer is bound to each output tensor.
  g_backend.outputData.assign(numOutputs, nullptr);
  for (uint32_t o = 0; o < numOutputs; o++) {
    Qnn_Tensor_t& t = outputs[o];
    const uint32_t rank = QNN_TENSOR_GET_RANK(t);
    const uint8_t* dynamic = QNN_TENSOR_GET_IS_DYNAMIC_DIMENSIONS(t);
    if (rank > 0 && dynamic != nullptr && dynamic[rank - 1] != 0) {
      QNN_TENSOR_GET_DIMENSIONS(t)[rank - 1] = g_backend.produced[call];  // shape of this result
    }
    if (o == 0 && call < g_backend.output0TypeAfter.size() &&
        g_backend.output0TypeAfter[call] != QNN_DATATYPE_UNDEFINED) {
      QNN_TENSOR_SET_DATA_TYPE(t, g_backend.output0TypeAfter[call]);
    }
    const bool isFloat = QNN_TENSOR_GET_DATA_TYPE(t) == QNN_DATATYPE_FLOAT_32;
    const size_t bytes = elementCount(t) * (isFloat ? sizeof(float) : sizeof(uint8_t));
    const Qnn_ClientBuffer_t cb = QNN_TENSOR_GET_CLIENT_BUF(t);
    if (cb.data == nullptr || bytes > cb.dataSize) {
      fail("call %zu, output %u: a result of %zu bytes does not fit dataSize %u", call, o, bytes, cb.dataSize);
      continue;
    }
    // The backend may fill all dataSize bytes, so the bound buffer has to be at least that large.
    size_t writable = bytes;
    const size_t block = blockSize(cb.data);
    if (block != 0 && block < cb.dataSize) {
      fail("call %zu, output %u: the bound buffer holds %zu bytes, less than the tensor's dataSize %u "
           "(heap overflow when the backend fills it; this call writes %zu bytes)",
           call, o, block, cb.dataSize, bytes);
      writable = (std::min)(bytes, block);  // reported; do not really overflow the heap
    }
    if (isFloat) {
      float* v = static_cast<float*>(cb.data);
      for (size_t i = 0; i < writable / sizeof(float); i++) v[i] = outputF32(call, o, i);
    } else {
      uint8_t* v = static_cast<uint8_t*>(cb.data);
      for (size_t i = 0; i < writable; i++) v[i] = outputU8(call, o, i);
    }
    g_backend.outputData[o] = cb.data;
  }
  return QNN_GRAPH_NO_ERROR;
}

// -------------------------------------------------------------------------------------------------
// An engine on the fake backend, set up like LibAppBuilder sets up a model loaded from a model
// library: composeGraphs(), then setupInputAndOutputTensors() (done by the tests).
// -------------------------------------------------------------------------------------------------
std::unique_ptr<QnnInferenceEngine> makeEngine(const ModelSpec& model, OutputDataType outputType,
                                               qnn_app::ProfilingLevel profiling = qnn_app::ProfilingLevel::OFF);

// -------------------------------------------------------------------------------------------------
// The fake profiling API: a made-up event tree that exercises the walk over sub-events. A real HTP
// backend reported its timing events at the top level (QAIRT 2.51.40); this tree nests some of them to
// make sure a backend that does so is read as well, and has NODE events (which a DETAILED profile holds
// by the thousand) that carry sub-events the engine must not descend into.
//
//   1 EXECUTE 900us                     2 NODE (sub-event 99: HTP accel 7777us, must be ignored)
//   |- 3 HTP host RPC 120us
//   |- 4 HTP RPC 80us
//   |  |- 5 HTP accel 55us
//   |  |  `- 8 HTP host RPC 999us   (deeper duplicate: the first, shallower one wins)
//   |  |     `- 9, 10, 11, 12 other events (type 5555): a walk that knows what to look for stops before them
//   |  `- 6 HTP accel cycles 1000 (unit CYCLES)
//   `- 7 EXECUTE_DEVICE 4 (unit CYCLES: not a time, must not be reported as microseconds)
// -------------------------------------------------------------------------------------------------
constexpr uint32_t kHtpHostRpc = 3001, kHtpRpc = 3002, kHtpAccelCycles = 3003, kHtpAccel = 3004;
constexpr uint32_t kOtherEvent = 5555;
size_t g_eventDataCalls = 0;  // profileGetEventData() calls: the cost of a walk

struct FakeEvent {
  QnnProfile_EventId_t id;
  uint32_t type;
  uint32_t unit;
  uint64_t value;
  std::vector<QnnProfile_EventId_t> children;
};
const std::vector<FakeEvent> g_events = {
    {1, QNN_PROFILE_EVENTTYPE_EXECUTE, QNN_PROFILE_EVENTUNIT_MICROSEC, 900, {3, 4, 7}},
    {2, QNN_PROFILE_EVENTTYPE_NODE, QNN_PROFILE_EVENTUNIT_MICROSEC, 5, {99}},
    {3, kHtpHostRpc, QNN_PROFILE_EVENTUNIT_MICROSEC, 120, {}},
    {4, kHtpRpc, QNN_PROFILE_EVENTUNIT_MICROSEC, 80, {5, 6}},
    {5, kHtpAccel, QNN_PROFILE_EVENTUNIT_MICROSEC, 55, {8}},
    {6, kHtpAccelCycles, QNN_PROFILE_EVENTUNIT_CYCLES, 1000, {}},
    {7, QNN_PROFILE_EVENTTYPE_EXECUTE_DEVICE, QNN_PROFILE_EVENTUNIT_CYCLES, 4, {}},
    {8, kHtpHostRpc, QNN_PROFILE_EVENTUNIT_MICROSEC, 999, {9, 10, 11, 12}},
    {9, kOtherEvent, QNN_PROFILE_EVENTUNIT_MICROSEC, 1, {}},
    {10, kOtherEvent, QNN_PROFILE_EVENTUNIT_MICROSEC, 2, {}},
    {11, kOtherEvent, QNN_PROFILE_EVENTUNIT_MICROSEC, 3, {}},
    {12, kOtherEvent, QNN_PROFILE_EVENTUNIT_MICROSEC, 4, {}},
    {99, kHtpAccel, QNN_PROFILE_EVENTUNIT_MICROSEC, 7777, {}},
};
const std::vector<QnnProfile_EventId_t> g_topLevel = {1, 2};

const FakeEvent* findEvent(QnnProfile_EventId_t id) {
  for (const auto& e : g_events) {
    if (e.id == id) return &e;
  }
  return nullptr;
}

Qnn_ErrorHandle_t fakeProfileCreate(Qnn_BackendHandle_t, QnnProfile_Level_t, Qnn_ProfileHandle_t* handle) {
  *handle = reinterpret_cast<Qnn_ProfileHandle_t>(static_cast<uintptr_t>(1));  // opaque
  return QNN_PROFILE_NO_ERROR;
}
Qnn_ErrorHandle_t fakeProfileFree(Qnn_ProfileHandle_t) { return QNN_PROFILE_NO_ERROR; }
Qnn_ErrorHandle_t fakeProfileGetEvents(Qnn_ProfileHandle_t, const QnnProfile_EventId_t** events, uint32_t* num) {
  *events = g_topLevel.data();
  *num    = static_cast<uint32_t>(g_topLevel.size());
  return QNN_PROFILE_NO_ERROR;
}
Qnn_ErrorHandle_t fakeProfileGetSubEvents(QnnProfile_EventId_t id, const QnnProfile_EventId_t** events, uint32_t* num) {
  const FakeEvent* e = findEvent(id);
  if (e == nullptr) return QNN_PROFILE_ERROR_INVALID_ARGUMENT;
  *events = e->children.empty() ? nullptr : e->children.data();
  *num    = static_cast<uint32_t>(e->children.size());
  return QNN_PROFILE_NO_ERROR;
}
Qnn_ErrorHandle_t fakeProfileGetEventData(QnnProfile_EventId_t id, QnnProfile_EventData_t* data) {
  g_eventDataCalls++;
  const FakeEvent* e = findEvent(id);
  if (e == nullptr) return QNN_PROFILE_ERROR_INVALID_ARGUMENT;
  data->type       = e->type;
  data->unit       = e->unit;
  data->value      = e->value;
  data->identifier = "fake";
  return QNN_PROFILE_NO_ERROR;
}

std::unique_ptr<QnnInferenceEngine> makeEngine(const ModelSpec& model, OutputDataType outputType,
                                               qnn_app::ProfilingLevel profiling) {
  qnn_app::QnnFunctionPointers fp{};
  fp.composeGraphsFnHandle            = fakeComposeGraphs;
  fp.qnnInterface.graphExecute        = fakeGraphExecute;
  fp.qnnInterface.profileCreate       = fakeProfileCreate;
  fp.qnnInterface.profileFree         = fakeProfileFree;
  fp.qnnInterface.profileGetEvents    = fakeProfileGetEvents;
  fp.qnnInterface.profileGetSubEvents = fakeProfileGetSubEvents;
  fp.qnnInterface.profileGetEventData = fakeProfileGetEventData;
  std::unique_ptr<QnnInferenceEngine> engine(new QnnInferenceEngine(
      fp, "", "", nullptr, "", false, outputType, iotensor::InputDataType::FLOAT,
      profiling, false, "", "", {}, "", {}));
  if (profiling != qnn_app::ProfilingLevel::OFF && engine->initializeProfiling() != qnn_app::StatusCode::SUCCESS) {
    fail("initializeProfiling() failed");
    return nullptr;
  }
  g_model = &model;
  if (engine->composeGraphs() != qnn_app::StatusCode::SUCCESS) {
    fail("composeGraphs() failed");
    return nullptr;
  }
  return engine;
}

struct Outputs {
  std::vector<uint8_t*> buffers;
  std::vector<size_t> sizes;
};

// One inference of graph 0. 'sharedSize' != 0: the outputs are packed into the shared region that
// starts at the lowest input address, as for a QNNContextProc (Svc process).
bool infer(QnnInferenceEngine& engine, std::vector<uint8_t*> inputs, Outputs& out, size_t sharedSize) {
  out.buffers.clear();
  out.sizes.clear();
  if (sharedSize != 0) out.sizes.push_back(12345);  // the Svc process's "outputs in shared memory" marker
  return engine.executeGraphsBuffers(inputs, out.buffers, out.sizes, "default", 0, sharedSize, false) ==
         qnn_app::StatusCode::SUCCESS;
}

// -------------------------------------------------------------------------------------------------
// dynamic-output
// -------------------------------------------------------------------------------------------------
// Output 'y' has a dynamic last dimension (at most 100): the backend produces 100, 40, 100, 25 and
// 100 elements in five calls. Every call must return exactly the elements of that call, and no
// buffer smaller than the tensor's dataSize may be bound to an output (a heap overflow as soon as a
// call produces more elements than the one before). Output 'z' is a static float32 [1, 4].
struct DynamicCase {
  const char* name;
  Qnn_DataType_t yType;                    // data type of 'y' in the model
  OutputDataType mode;                     // FLOAT_ONLY: outputs are returned as float32
  bool sharedMemory;                       // outputs packed into a shared region (Svc process)
  std::vector<Qnn_DataType_t> yTypeAfter;  // data type 'y' has after each call (UNDEFINED: same)
};

void runDynamicCase(const DynamicCase& c) {
  const std::vector<uint32_t> produced = {100, 40, 100, 25, 100};
  const ModelSpec model{{{"x", QNN_DATATYPE_FLOAT_32, {1, 4}, false}},
                        {{"y", c.yType, {1, 100}, true}, {"z", QNN_DATATYPE_FLOAT_32, {1, 4}, false}}};
  const int failuresBefore = g_failures;
  {
    auto engine = makeEngine(model, c.mode);
    if (!engine) return;
    if (engine->setupInputAndOutputTensors() != qnn_app::StatusCode::SUCCESS) {
      fail("%s: setupInputAndOutputTensors() failed", c.name);
      return;
    }
    g_backend = Backend{};
    g_backend.produced = produced;
    g_backend.output0TypeAfter = c.yTypeAfter;

    std::vector<float> sharedRegion(1024);  // shared memory: inputs first, then the outputs
    std::vector<float> ownInput(4);
    Qnn_DataType_t yType = c.yType;         // data type of 'y' before the call
    for (size_t call = 0; call < produced.size(); call++) {
      float* in = c.sharedMemory ? sharedRegion.data() : ownInput.data();
      for (size_t i = 0; i < 4; i++) in[i] = inputValue(call, 0, i);
      uint8_t* const shared = reinterpret_cast<uint8_t*>(sharedRegion.data());

      Outputs out;
      if (!infer(*engine, {reinterpret_cast<uint8_t*>(in)}, out,
                 c.sharedMemory ? sharedRegion.size() * sizeof(float) : 0)) {
        fail("%s, call %zu: executeGraphsBuffers() failed", c.name, call);
        continue;
      }
      const Qnn_DataType_t yTypeBefore = yType;
      if (call < c.yTypeAfter.size() && c.yTypeAfter[call] != QNN_DATATYPE_UNDEFINED) {
        yType = c.yTypeAfter[call];
      }
      if (out.buffers.size() != 2 || out.sizes.size() != 2) {
        fail("%s, call %zu: %zu outputs (%zu sizes), expected 2", c.name, call, out.buffers.size(), out.sizes.size());
        continue;
      }

      // 'y': this call's elements, converted to float32 or not.
      const size_t n = produced[call];
      const bool yConverted = yType != QNN_DATATYPE_FLOAT_32 && c.mode == OutputDataType::FLOAT_ONLY;
      const bool yFloat = yType == QNN_DATATYPE_FLOAT_32 || yConverted;
      const size_t yBytes = n * (yFloat ? sizeof(float) : sizeof(uint8_t));
      if (out.sizes[0] != yBytes) {
        fail("%s, call %zu: output 'y' reported as %zu bytes; this call produced %zu elements = %zu bytes",
             c.name, call, out.sizes[0], n, yBytes);
      }
      for (size_t i = 0; i < n && out.sizes[0] == yBytes; i++) {
        const float got = yFloat ? reinterpret_cast<const float*>(out.buffers[0])[i] : out.buffers[0][i];
        const float want = yType == QNN_DATATYPE_FLOAT_32 ? outputF32(call, 0, i) : outputU8(call, 0, i);
        if (got != want) {
          fail("%s, call %zu: output 'y' element %zu is %g, expected %g", c.name, call, i, got, want);
          break;
        }
      }
      // 'z': static.
      if (out.sizes[1] != 4 * sizeof(float)) {
        fail("%s, call %zu: output 'z' reported as %zu bytes, expected 16", c.name, call, out.sizes[1]);
      } else {
        for (size_t i = 0; i < 4; i++) {
          const float got = reinterpret_cast<const float*>(out.buffers[1])[i];
          if (got != outputF32(call, 1, i)) {
            fail("%s, call %zu: output 'z' element %zu is %g, expected %g", c.name, call, i, got, outputF32(call, 1, i));
            break;
          }
        }
      }

      // Where the outputs are.
      if (c.sharedMemory) {
        if (out.buffers[0] != shared || out.buffers[1] != shared + yBytes) {
          fail("%s, call %zu: shared-memory outputs at offsets %td and %td, expected 0 and %zu (packed by "
               "this call's sizes)", c.name, call, out.buffers[0] - shared, out.buffers[1] - shared, yBytes);
        }
      } else {
        // In place: the buffer the backend wrote is the one returned (zero-copy output).
        const bool zeroCopy = zeroCopyRequested();
        const bool yInPlace = zeroCopy && !yConverted &&
                              (yTypeBefore == QNN_DATATYPE_FLOAT_32 || c.mode == OutputDataType::NATIVE_ONLY);
        if ((out.buffers[0] == g_backend.outputData[0]) != yInPlace) {
          fail("%s, call %zu: output 'y' %s the buffer the backend wrote", c.name, call,
               yInPlace ? "is not" : "is unexpectedly");
        }
        if ((out.buffers[1] == g_backend.outputData[1]) != zeroCopy) {
          fail("%s, call %zu: output 'z' %s the buffer the backend wrote", c.name, call,
               zeroCopy ? "is not" : "is unexpectedly");
        }
        for (size_t o = 0; o < 2; o++) {
          const size_t block = blockSize(out.buffers[o]);
          if (block != 0 && block < out.sizes[o]) {
            fail("%s, call %zu: output %zu is reported as %zu bytes, but its buffer holds %zu",
                 c.name, call, o, out.sizes[o], block);
          }
          std::free(out.buffers[o]);  // the caller owns non-shared outputs (pooledOutputs == false)
        }
      }
    }
    if (g_backend.calls != produced.size()) {
      fail("%s: graphExecute() called %zu times, expected %zu", c.name, g_backend.calls, produced.size());
    }
  }  // engine teardown
  std::printf("%s: %s\n", c.name, g_failures == failuresBefore ? "ok" : "FAILED");
}

void testDynamicOutput() {
  const std::vector<DynamicCase> cases = {
      {"float32 output", QNN_DATATYPE_FLOAT_32, OutputDataType::FLOAT_ONLY, false, {}},
      {"uint8 output, native", QNN_DATATYPE_UFIXED_POINT_8, OutputDataType::NATIVE_ONLY, false, {}},
      {"uint8 output, converted to float32", QNN_DATATYPE_UFIXED_POINT_8, OutputDataType::FLOAT_ONLY, false, {}},
      {"float32 output, shared memory", QNN_DATATYPE_FLOAT_32, OutputDataType::FLOAT_ONLY, true, {}},
      {"uint8 output, converted to float32, shared memory", QNN_DATATYPE_UFIXED_POINT_8,
       OutputDataType::FLOAT_ONLY, true, {}},
      // graphExecute() may also change the data type of an output: from the second call on, 'y'
      // comes back as uint8 and has to be converted after all.
      {"float32 output that becomes uint8", QNN_DATATYPE_FLOAT_32, OutputDataType::FLOAT_ONLY, false,
       {QNN_DATATYPE_UNDEFINED, QNN_DATATYPE_UFIXED_POINT_8}},
  };
  for (const auto& c : cases) runDynamicCase(c);
}

// -------------------------------------------------------------------------------------------------
// timings
// -------------------------------------------------------------------------------------------------
// InferenceTimings of a call: the stage times add up, are measured around the real graphExecute(),
// and are not reported for a failed call; the profile events are only read when the caller asks for
// them (want_profile) and profiling is on, are found at every level of the event tree (first and
// shallowest of a type wins), and once the engine knows which events the backend reports, a walk stops
// as soon as it has found them.
void testTimings() {
  const ModelSpec model{{{"x", QNN_DATATYPE_FLOAT_32, {1, 4}, false}},
                        {{"z", QNN_DATATYPE_FLOAT_32, {1, 4}, false}}};
  constexpr unsigned kDelayUs = 3000;

  auto runOnce = [&](QnnInferenceEngine& engine, size_t call, InferenceTimings* timings, bool& ok) {
    std::vector<float> in(4);
    for (size_t i = 0; i < 4; i++) in[i] = inputValue(call, 0, i);
    std::vector<uint8_t*> inputs{reinterpret_cast<uint8_t*>(in.data())};
    std::vector<uint8_t*> outputs;
    std::vector<size_t> sizes;
    ok = engine.executeGraphsBuffers(inputs, outputs, sizes, "default", 0, 0, false, timings) ==
         qnn_app::StatusCode::SUCCESS;
    for (uint8_t* o : outputs) std::free(o);
  };
  auto expect = [&](bool cond, const char* what) {
    if (!cond) fail("timings: %s", what);
  };

  // 1) Profiling off: stage times only.
  {
    auto engine = makeEngine(model, OutputDataType::FLOAT_ONLY);
    if (!engine || engine->setupInputAndOutputTensors() != qnn_app::StatusCode::SUCCESS) {
      fail("timings: engine setup failed");
      return;
    }
    g_backend = Backend{};
    g_backend.produced = {0, 0, 0, 0};
    g_backend.executeDelayUs = kDelayUs;
    InferenceTimings t;
    t.execute_us = 777;  // stale values from an earlier call must not survive
    bool ok = false;
    runOnce(*engine, 0, &t, ok);
    expect(ok, "inference failed");
    expect(t.engine_valid, "engine_valid not set after a successful call");
    expect(t.execute_us >= kDelayUs - 500 && t.execute_us < 2000000, "execute_us does not cover the graphExecute() call");
    expect(t.input_prep_us + t.execute_us + t.output_post_us <= t.engine_total_us,
           "stage times add up to more than the engine total");
    expect(t.engine_total_us >= t.execute_us, "engine_total_us is smaller than execute_us");
    expect(!t.profile.valid, "profile reported with profiling off");

    // nullptr timings keep working.
    runOnce(*engine, 1, nullptr, ok);
    expect(ok, "inference without timings failed");

    // A failed call reports no engine timings.
    g_backend.failExecute = true;
    InferenceTimings tf;
    tf.execute_us = 5;
    runOnce(*engine, 2, &tf, ok);
    expect(!ok, "a failing graphExecute() was not reported");
    expect(!tf.engine_valid && tf.execute_us == 0, "timings of a failed call must not look valid");
  }

  // 2) Profiling on: the events below the execute event are found, nothing else is invented.
  {
    auto engine = makeEngine(model, OutputDataType::FLOAT_ONLY, qnn_app::ProfilingLevel::BASIC);
    if (!engine || engine->setupInputAndOutputTensors() != qnn_app::StatusCode::SUCCESS) {
      fail("timings: profiled engine setup failed");
      return;
    }
    g_backend = Backend{};
    g_backend.produced = {0, 0, 0};
    g_backend.executeDelayUs = 1000;
    bool ok = false;

    // Not asked for: the events are not read at all, even with profiling on.
    InferenceTimings plain;
    g_eventDataCalls = 0;
    runOnce(*engine, 0, &plain, ok);
    expect(ok && plain.engine_valid, "profiled inference without want_profile failed");
    expect(!plain.profile.valid && g_eventDataCalls == 0, "profile events were read although nobody asked for them");

    // Asked for: the first walk goes through the whole tree.
    InferenceTimings t;
    t.want_profile = true;
    g_eventDataCalls = 0;
    runOnce(*engine, 1, &t, ok);
    const size_t fullWalk = g_eventDataCalls;
    expect(ok && t.engine_valid, "profiled inference failed");
    expect(t.want_profile, "the want_profile request was lost");
    const QnnProfileSample& p = t.profile;
    expect(p.valid, "profile not read with profiling on");
    expect(p.execute_us == 900, "EXECUTE event (top level) not found");
    expect(p.htp_host_rpc_us == 120, "HTP host RPC event: the shallowest one must win over the nested duplicate");
    expect(p.htp_rpc_us == 80, "HTP RPC event (level 2) not found");
    expect(p.htp_accel_us == 55, "HTP accelerator event (level 3) not found, or taken from below a NODE event");
    expect(p.htp_accel_cycles == 1000, "HTP accelerator cycles not found");
    expect(p.device_us == -1, "an event in cycles was reported as microseconds");
    expect(p.queue_wait_us == -1 && p.htp_accel_excl_wait_us == -1, "an event the backend did not report was invented");
    expect(fullWalk == 12, "the first walk must visit every event except those below a NODE event");

    // The next walk knows which events the backend reports and stops once it has found them.
    InferenceTimings t2;
    t2.want_profile = true;
    g_eventDataCalls = 0;
    runOnce(*engine, 2, &t2, ok);
    const QnnProfileSample& p2 = t2.profile;
    expect(ok && p2.valid, "second profiled inference failed");
    expect(g_eventDataCalls < fullWalk, "a walk with known events did not stop early");
    expect(p2.execute_us == p.execute_us && p2.htp_host_rpc_us == p.htp_host_rpc_us && p2.htp_rpc_us == p.htp_rpc_us &&
               p2.htp_accel_us == p.htp_accel_us && p2.htp_accel_cycles == p.htp_accel_cycles &&
               p2.device_us == -1 && p2.queue_wait_us == -1 && p2.htp_accel_excl_wait_us == -1,
           "the early-stopping walk reported other values than the complete one");

    expect(engine->getProfilingEvent(kHtpAccel) == 55, "getProfilingEvent() does not look below the top level");
    expect(engine->getProfilingEvent(QNN_PROFILE_EVENTTYPE_EXECUTE) == 900, "getProfilingEvent(EXECUTE)");
    expect(engine->getProfilingEvent(424242) == 0, "getProfilingEvent() of an unknown type must be 0");
  }
  std::printf("timings: %s\n", g_failures == 0 ? "ok" : "FAILED");
}

}  // namespace

int main(int argc, char** argv) {
  std::setvbuf(stdout, nullptr, _IONBF, 0);  // keep the output of a test that crashes
  // Logging set up as the library does before it loads a model (composeGraphs() needs it).
  if (!qnn::log::initializeLogging()) {
    std::printf("cannot initialize logging\n");
    return 2;
  }
  qnn::log::setLogLevel(QNN_LOG_LEVEL_ERROR);

  const std::string what = argc == 2 ? argv[1] : "";
  std::printf("zero-copy I/O: %s\n", zeroCopyRequested() ? "on" : "off (QAI_APPBUILDER_ZERO_COPY_IO)");
  if (what == "dynamic-output") {
    testDynamicOutput();
  } else if (what == "timings") {
    testTimings();
  } else {
    std::fprintf(stderr, "usage: %s dynamic-output | timings\n", argc > 0 ? argv[0] : "test");
    return 2;
  }
  if (g_failures != 0) {
    std::printf("%d check(s) failed\n", g_failures);
    return 1;
  }
  std::printf("all checks passed\n");
  return 0;
}
