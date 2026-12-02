//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef LLAMA_MOE_PLACEMENT_H
#define LLAMA_MOE_PLACEMENT_H

#include <cstdint>
#include <string>
#include <vector>

namespace llama_moe
{
constexpr uint64_t kDefaultSafetyBytes = 768ULL << 20;
constexpr uint64_t kMtpKvFractionDivisor = 4;
constexpr uint64_t kMtpComputeFractionDivisor = 4;

struct Inputs
{
    uint32_t n_layers = 0;
    uint32_t expert_count = 0;
    std::vector<uint64_t> expert_bytes_per_layer;
    uint64_t other_weight_bytes = 0;
    uint64_t kv_bytes = 0;
    uint64_t rs_bytes = 0;
    uint64_t compute_bytes = 0;
    uint64_t ckpt_bytes = 0;
    uint64_t gpu_budget_bytes = 0;
    uint64_t safety_bytes = kDefaultSafetyBytes;
    int explicit_cpu_layers = -1;
};

struct Result
{
    bool ok = false;
    int n_cpu_moe = 0;
    uint64_t gpu_bytes = 0;
    uint64_t cpu_bytes = 0;
    std::string reason;
};

struct TensorEntry
{
    std::string name;
    uint64_t bytes = 0;
};

struct WeightLedger
{
    uint32_t block_count = 0;
    uint32_t unloaded_blocks = 0;
    std::vector<uint64_t> expert_bytes_per_layer;
    uint64_t other_weight_bytes = 0;
};

Result PlanCpuMoe(const Inputs &in);

void ApplyMtpLedgerTerms(Inputs &in, int draft_n_max);

uint32_t LoadedBlockCount(uint32_t file_block_count, uint32_t nextn_layers, bool keep_nextn_blocks);

WeightLedger BuildWeightLedger(const std::vector<TensorEntry> &tensors, uint32_t file_block_count,
                               uint32_t nextn_layers, bool keep_nextn_blocks);

bool ParseBlockIndex(const std::string &tensor_name, uint32_t *layer_out);

bool ParseRoutedExpertTensor(const std::string &tensor_name, uint32_t *layer_out);

bool UserOverridesPlacement(const std::vector<std::string> &extra_args);

bool IsWholeLayerMode(const std::string &mode);

int WholeLayerGpuLayers(uint32_t file_block_count, int n_cpu_moe);

std::string DescribeLedger(const Inputs &in, const Result &result);
}

#endif
