//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef LLAMA_CPP_H
#define LLAMA_CPP_H

#include "context_base.h"
#include "fast_hash.h"

#include <atomic>
#include <vector>

class TargetWeightsLoadError : public std::runtime_error
{
public:
    using std::runtime_error::runtime_error;
};

bool LlamaCppHasHtpDevice();

void EnsureGgmlBackendsLoaded();

void LlamaCppApplyHtpSpeculativeEnvDefaults(const json &model_json, const std::vector<std::string> &devices,
                                            const std::string &model_dir);

class LLAMACppBuilder : public ContextBase
{
public:
    explicit LLAMACppBuilder(const ModelInstanceConfig &config);

    ~LLAMACppBuilder() override;

    bool Query(const ModelInput &model_input, const Callback &callback,
               PrefillHeartbeatCallback prefill_heartbeat = nullptr) override;

    bool Stop() override;

    size_t TokenLength(const std::string &text) override;

    bool CanSplitTokenLength(const std::string &head, const std::string &tail) const override;

    json HandleProfile() override;

    int SetParams(const std::string &key, const std::string &value) override;

    bool was_stopped_by_output_limit() const override { return stopped_by_output_limit_; }

    bool was_stopped_by_repeat_guard() const override { return stopped_by_repeat_guard_; }

    json GetLastQueryTraceMetrics() const override;

    static void SetPrefixCacheEnabled(bool enabled);

    static void SetDegenerateRepeatGuardEnabled(bool enabled);

    static void SetDegenerateRepeatGuardMaxPeriod(int max_period);

    static void SetDegenerateRepeatGuardMinSpanBytes(int min_span_bytes);

    static void SetPrefixHeadCheckpoints(int n, bool from_config);

    static bool ApplyPlannedHeadCheckpoints(int n);

    bool UsesCrossRequestPrefixCache() const override;

    bool SupportsAttnOnlyEvict() const override;

    void ClearConversationState() override;

private:
    class Impl;

    Impl *impl_;
    std::atomic<bool> stopped_by_output_limit_{false};
    std::atomic<bool> stopped_by_repeat_guard_{false};
    std::mutex token_length_mutex_;
    ankerl::unordered_dense::map<std::string, size_t, Xxh3StringHash> token_length_cache_;
    size_t token_length_cache_bytes_ = 0;
    std::string pretokenized_text_;
    std::vector<int32_t> pretokenized_;
};

#endif
