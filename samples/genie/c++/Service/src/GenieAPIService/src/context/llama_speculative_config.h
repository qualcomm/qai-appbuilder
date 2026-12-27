//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef LLAMA_SPECULATIVE_CONFIG_H
#define LLAMA_SPECULATIVE_CONFIG_H

#include <cstdint>
#include <string>
#include <vector>
#include <nlohmann/json.hpp>

#include "llama_runtime_planner.h"
#include "llama_spec_policy.h"

using json = nlohmann::ordered_json;

namespace llama_speculative
{

struct DraftModelConfig
{
    bool present = false;
    std::string path;
    std::string spec_type;
    int spec_draft_n_max = 0;
    double spec_draft_p_min = 0.0;
    bool required = true;
    std::string flash_attn;
    std::string draft_flash_attn;
    std::string target_samplers;
    float target_temp = 0.2f;
    int target_top_k = 10;
    float target_top_p = -1.0f;
    int ngram_mod_n_min = -1;
    int ngram_mod_n_match = 16;
    bool ngram_mod = true;
    int n_gpu_layers = 99;
    int fit_target_mib = -1;
    int n_threads = -1;
    int n_threads_batch = -1;
    int ffn_cpu_layers = -1;
    int max_alloc_mib = -1;
    int n_ubatch = -1;
    int n_batch = -1;
    std::string planner;

    static DraftModelConfig ParseFrom(const json &model_config_json);

    llama_spec::SpecMode mode() const
    {
        return llama_spec::ResolveSpecMode(present, path, spec_type);
    }

    void ClearDraftFree()
    {
        if (mode().draft_free)
        {
            present = false;
        }
    }
};

std::string FindMainGguf(const std::string &model_dir, const std::string &draft_gguf_path);

uint64_t EstimateSpeculativeMemoryRequirement(const std::string &model_dir,
                                               const std::string &draft_relative_path,
                                               uint64_t context_size);

uint64_t GetAvailablePhysicalMemoryBytes();

uint64_t GetTotalPhysicalMemoryBytes();

uint64_t ResolveContextSizeByPhysicalMemory();

bool SpeculativeFitsFullGpu(const std::string &model_dir, const std::string &draft_relative_path,
                            uint64_t context_size, uint64_t *required_out, uint64_t *available_out);

llama_runtime::RuntimePlan PlanSpeculativeRuntime(const std::string &model_dir,
                                                  const DraftModelConfig &cfg,
                                                  uint64_t context_size);

uint32_t ReadGgufBlockCount(const std::string &gguf_path);

struct GgufMoeLayout
{
    bool ok = false;
    uint32_t block_count = 0;
    uint32_t expert_count = 0;
    uint32_t nextn_layers = 0;
    uint32_t unloaded_blocks = 0;
    std::vector<uint64_t> expert_bytes_per_layer;
    uint64_t other_weight_bytes = 0;
};

GgufMoeLayout ReadGgufMoeLayout(const std::string &gguf_path, bool keep_nextn_blocks = false);

uint64_t EstimateAttentionKvBytes(const std::string &gguf_path, uint64_t context_size);

uint64_t EstimateHtpMappedBytes(const std::string &gguf_path, uint64_t context_size);

uint64_t EstimateMainModelBytes(const std::string &model_dir, const std::string &draft_relative_path,
                                uint64_t context_size);

uint64_t GetGpuFreeBytes();

uint64_t GetHtpBudgetBytes();

constexpr uint32_t kDflashFfnCpuLayersDefault = 30;

std::string BuildDflashFfnCpuOverride(uint32_t block_count, uint32_t cpu_layers);

}

#endif
