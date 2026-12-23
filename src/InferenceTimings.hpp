//==============================================================================
//
// Copyright (c) 2026, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================
#pragma once

#include <chrono>
#include <cstdint>

/////////////////////////////////////////////////////////////////////////////
/// Per-call timing record of one in-process inference.
///
/// It is an OUT parameter of the call that produced it, never shared state: a caller that passes
/// its own InferenceTimings gets exactly the numbers of that call, whatever other threads do.
///
/// All durations are wall-clock microseconds measured with std::chrono::steady_clock.
/// Header only and platform independent (Windows / Linux / Android).
/////////////////////////////////////////////////////////////////////////////

/// Timing events reported by the QNN backend for the last graph execution. Only filled when the model
/// was loaded with QNN profiling on (level BASIC / DETAILED), the caller asked for the events
/// (InferenceTimings::want_profile) and the backend reports the event. -1 means "not reported" (a
/// real value is never negative).
struct QnnProfileSample {
    bool    valid = false;               ///< the event tree was read after this execution
    int64_t execute_us = -1;             ///< QNN_PROFILE_EVENTTYPE_EXECUTE
    int64_t queue_wait_us = -1;          ///< QNN_PROFILE_EVENTTYPE_EXECUTE_QUEUE_WAIT
    int64_t preprocess_us = -1;          ///< QNN_PROFILE_EVENTTYPE_EXECUTE_PREPROCESS
    int64_t device_us = -1;              ///< QNN_PROFILE_EVENTTYPE_EXECUTE_DEVICE
    int64_t postprocess_us = -1;         ///< QNN_PROFILE_EVENTTYPE_EXECUTE_POSTPROCESS
    int64_t htp_host_rpc_us = -1;        ///< HTP 3001: RPC on the ARM / host side
    int64_t htp_rpc_us = -1;             ///< HTP 3002: RPC on the HTP side
    int64_t htp_accel_cycles = -1;       ///< HTP 3003: accelerator cycles (DETAILED level only)
    int64_t htp_accel_us = -1;           ///< HTP 3004: accelerator time incl. wait
    int64_t htp_accel_excl_wait_us = -1; ///< HTP 3012: accelerator time excluding wait
    uint64_t read_us = 0;                ///< cost of reading the event tree (observer overhead)
};

struct InferenceTimings {
    /// IN: also read the QNN profile events of this execution into 'profile'. Walking the event tree
    /// costs time on every call (more at the DETAILED level), so it is only done on request. No effect
    /// when the model was loaded with profiling off. Every other field is an OUT value.
    bool     want_profile = false;
    bool     engine_valid = false;   ///< the stage times below were filled (the call succeeded)
    uint64_t input_prep_us = 0;      ///< bind / copy / convert inputs, prepare output buffers
    uint64_t execute_us = 0;         ///< QnnGraph_execute() only
    uint64_t output_post_us = 0;     ///< after execute: read back, convert, copy outputs
    uint64_t engine_total_us = 0;    ///< the whole engine call (includes profile read-out)
    uint64_t call_total_us = 0;      ///< the whole LibAppBuilder call (adds engine check-out / guards)
    QnnProfileSample profile;
};

namespace qai_timing {

using Clock = std::chrono::steady_clock;

inline uint64_t elapsedUs(Clock::time_point from, Clock::time_point to) {
    if (to <= from) return 0;
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::microseconds>(to - from).count());
}

}  // namespace qai_timing
