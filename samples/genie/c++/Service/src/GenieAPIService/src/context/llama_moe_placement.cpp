//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "llama_moe_placement.h"

#include <algorithm>
#include <cstring>

namespace llama_moe
{
namespace
{
uint64_t FixedBytes(const Inputs &in)
{
    return in.other_weight_bytes + in.kv_bytes + in.rs_bytes + in.compute_bytes + in.ckpt_bytes;
}

std::string Mib(uint64_t bytes)
{
    return std::to_string(bytes >> 20);
}

const char *const kExpertKinds[] = {"ffn_up_exps",   "ffn_down_exps",   "ffn_gate_exps",   "ffn_gate_up_exps",
                                    "ffn_up_chexps", "ffn_down_chexps", "ffn_gate_chexps", "ffn_gate_up_chexps"};

const char *const kPlacementFlags[] = {"-ngl",   "--gpu-layers", "--n-gpu-layers", "-ncmoe",
                                       "--n-cpu-moe", "-cmoe", "--cpu-moe", "-ot", "--override-tensor"};

bool ParseBlockPrefix(const std::string &tensor_name, uint32_t *layer_out, size_t *rest_out)
{
    if (tensor_name.compare(0, 4, "blk.") != 0)
    {
        return false;
    }
    size_t pos = 4;
    uint64_t layer = 0;
    size_t digits = 0;
    while (pos < tensor_name.size() && tensor_name[pos] >= '0' && tensor_name[pos] <= '9')
    {
        layer = layer * 10 + static_cast<uint64_t>(tensor_name[pos] - '0');
        ++pos;
        if (++digits > 6)
        {
            return false;
        }
    }
    if (digits == 0 || pos >= tensor_name.size() || tensor_name[pos] != '.')
    {
        return false;
    }
    *layer_out = static_cast<uint32_t>(layer);
    *rest_out = pos + 1;
    return true;
}
}

Result PlanCpuMoe(const Inputs &in)
{
    Result result;
    if (in.expert_count == 0)
    {
        result.reason = "not_moe";
        return result;
    }
    if (in.n_layers == 0 || in.expert_bytes_per_layer.size() != in.n_layers)
    {
        result.reason = "layer_table_mismatch";
        return result;
    }

    std::vector<uint64_t> expert_suffix(in.n_layers + 1, 0);
    for (uint32_t i = in.n_layers; i > 0; --i)
    {
        expert_suffix[i - 1] = expert_suffix[i] + in.expert_bytes_per_layer[i - 1];
    }
    const uint64_t expert_total = expert_suffix.front();
    const uint64_t fixed = FixedBytes(in);

    const auto fill = [&](uint32_t n)
    {
        result.n_cpu_moe = static_cast<int>(n);
        result.gpu_bytes = fixed + expert_suffix[n];
        result.cpu_bytes = expert_total - expert_suffix[n];
    };

    if (in.explicit_cpu_layers >= 0)
    {
        fill(std::min<uint32_t>(static_cast<uint32_t>(in.explicit_cpu_layers), in.n_layers));
        result.ok = true;
        const bool over_budget = in.gpu_budget_bytes > 0 && result.gpu_bytes + in.safety_bytes > in.gpu_budget_bytes;
        result.reason = over_budget ? "explicit_over_budget" : "explicit";
        return result;
    }

    if (in.gpu_budget_bytes == 0)
    {
        result.reason = "gpu_budget_unknown";
        return result;
    }

    for (uint32_t n = 0; n <= in.n_layers; ++n)
    {
        fill(n);
        if (result.gpu_bytes + in.safety_bytes <= in.gpu_budget_bytes)
        {
            result.ok = true;
            result.reason = "auto";
            return result;
        }
    }
    result.reason = "no_fit";
    return result;
}

void ApplyMtpLedgerTerms(Inputs &in, int draft_n_max)
{
    const uint64_t rollback_rows = draft_n_max > 0 ? static_cast<uint64_t>(draft_n_max) : 0;
    in.rs_bytes += in.rs_bytes * rollback_rows;
    in.kv_bytes += in.kv_bytes / kMtpKvFractionDivisor;
    in.compute_bytes += in.compute_bytes / kMtpComputeFractionDivisor;
}

uint32_t LoadedBlockCount(uint32_t file_block_count, uint32_t nextn_layers, bool keep_nextn_blocks)
{
    if (keep_nextn_blocks || nextn_layers >= file_block_count)
    {
        return file_block_count;
    }
    return file_block_count - nextn_layers;
}

WeightLedger BuildWeightLedger(const std::vector<TensorEntry> &tensors, uint32_t file_block_count,
                               uint32_t nextn_layers, bool keep_nextn_blocks)
{
    WeightLedger ledger;
    const uint32_t loaded = LoadedBlockCount(file_block_count, nextn_layers, keep_nextn_blocks);
    ledger.block_count = loaded;
    ledger.unloaded_blocks = file_block_count - loaded;
    ledger.expert_bytes_per_layer.assign(loaded, 0);

    uint64_t total_bytes = 0;
    uint64_t expert_bytes = 0;
    uint64_t token_embd_bytes = 0;
    bool has_output_weight = false;
    for (const TensorEntry &tensor: tensors)
    {
        uint32_t block = 0;
        if (ParseBlockIndex(tensor.name, &block) && block >= loaded)
        {
            continue;
        }
        total_bytes += tensor.bytes;
        if (ParseRoutedExpertTensor(tensor.name, &block) && block < loaded)
        {
            ledger.expert_bytes_per_layer[block] += tensor.bytes;
            expert_bytes += tensor.bytes;
        }
        else if (tensor.name == "token_embd.weight")
        {
            token_embd_bytes = tensor.bytes;
        }
        else if (tensor.name == "output.weight")
        {
            has_output_weight = true;
        }
    }
    const uint64_t host_input_bytes = has_output_weight ? token_embd_bytes : 0;
    const uint64_t non_expert_bytes = total_bytes - expert_bytes;
    ledger.other_weight_bytes = non_expert_bytes > host_input_bytes ? non_expert_bytes - host_input_bytes : 0;
    return ledger;
}

bool ParseBlockIndex(const std::string &tensor_name, uint32_t *layer_out)
{
    uint32_t layer = 0;
    size_t rest = 0;
    if (!ParseBlockPrefix(tensor_name, &layer, &rest))
    {
        return false;
    }
    if (layer_out)
    {
        *layer_out = layer;
    }
    return true;
}

bool ParseRoutedExpertTensor(const std::string &tensor_name, uint32_t *layer_out)
{
    uint32_t layer = 0;
    size_t pos = 0;
    if (!ParseBlockPrefix(tensor_name, &layer, &pos))
    {
        return false;
    }
    for (const char *kind: kExpertKinds)
    {
        const size_t len = std::strlen(kind);
        if (tensor_name.compare(pos, len, kind) != 0)
        {
            continue;
        }
        const size_t end = pos + len;
        if (end == tensor_name.size() || tensor_name[end] == '.')
        {
            if (layer_out)
            {
                *layer_out = layer;
            }
            return true;
        }
    }
    return false;
}

bool UserOverridesPlacement(const std::vector<std::string> &extra_args)
{
    for (const std::string &arg: extra_args)
    {
        const std::string flag = arg.substr(0, arg.find('='));
        for (const char *known: kPlacementFlags)
        {
            if (flag == known)
            {
                return true;
            }
        }
    }
    return false;
}

bool IsWholeLayerMode(const std::string &mode)
{
    return mode == "layers";
}

int WholeLayerGpuLayers(uint32_t file_block_count, int n_cpu_moe)
{
    if (n_cpu_moe <= 0 || static_cast<uint32_t>(n_cpu_moe) >= file_block_count)
    {
        return -1;
    }
    return static_cast<int>(file_block_count) + 1 - n_cpu_moe;
}

std::string DescribeLedger(const Inputs &in, const Result &result)
{
    std::string text = "[MoePlacement] layers=" + std::to_string(in.n_layers) +
                       " experts=" + std::to_string(in.expert_count) +
                       " other=" + Mib(in.other_weight_bytes) +
                       "MiB kv=" + Mib(in.kv_bytes) +
                       "MiB rs=" + Mib(in.rs_bytes) +
                       "MiB compute=" + Mib(in.compute_bytes) +
                       "MiB ckpt=" + Mib(in.ckpt_bytes) +
                       "MiB budget=" + Mib(in.gpu_budget_bytes) +
                       "MiB safety=" + Mib(in.safety_bytes) + "MiB";
    text += std::string(" -> ok=") + (result.ok ? "1" : "0") +
            " n_cpu_moe=" + std::to_string(result.n_cpu_moe) +
            " gpu=" + Mib(result.gpu_bytes) +
            "MiB cpu_experts=" + Mib(result.cpu_bytes) +
            "MiB reason=" + result.reason;
    return text;
}
}
