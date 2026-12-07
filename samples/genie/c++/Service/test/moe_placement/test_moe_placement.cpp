//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "llama_moe_placement.h"

#include <cstdint>
#include <iostream>
#include <string>
#include <utility>
#include <vector>

namespace
{
int g_total = 0;
int g_failures = 0;

void Check(bool ok, const std::string &name, const std::string &detail = "")
{
    ++g_total;
    if (!ok) ++g_failures;
    std::cout << (ok ? "PASS " : "FAIL ") << name << "\n";
    if (!ok && !detail.empty()) std::cout << "  " << detail << "\n";
}

constexpr uint64_t kMiB = 1ULL << 20;

constexpr uint32_t kOrnithFileBlocks = 41;
constexpr uint32_t kOrnithLayers = 40;
constexpr uint64_t kOrnithExpertBytes = 452984832ULL;
constexpr uint64_t kOrnithOtherOnGpu = 1437952512ULL;
constexpr uint64_t kOrnithOtherWithMtpBlock = 1461924352ULL;
constexpr uint64_t kOrnithMtpBlockOtherBytes = 23971840ULL;
constexpr uint64_t kOrnithExpertTotalLoaded = 18203279360ULL;

void AddEntry(std::vector<llama_moe::TensorEntry> &out, const std::string &name, uint64_t bytes)
{
    out.push_back(llama_moe::TensorEntry{name, bytes});
}

uint64_t OrnithBlockExpertBytes(uint32_t block)
{
    return block < 5 ? 469762048ULL : kOrnithExpertBytes;
}

std::vector<llama_moe::TensorEntry> OrnithTensors(bool with_output_weight = true)
{
    std::vector<llama_moe::TensorEntry> tensors;
    AddEntry(tensors, "token_embd.weight", 286064640ULL);
    if (with_output_weight)
    {
        AddEntry(tensors, "output.weight", 417177600ULL);
    }
    AddEntry(tensors, "output_norm.weight", 8192ULL);
    for (uint32_t block = 0; block < kOrnithFileBlocks; ++block)
    {
        const std::string prefix = "blk." + std::to_string(block) + ".";
        const uint64_t half = 150994944ULL;
        AddEntry(tensors, prefix + "ffn_up_exps.weight", half);
        AddEntry(tensors, prefix + "ffn_gate_exps.weight", half);
        AddEntry(tensors, prefix + "ffn_down_exps.weight", block < 5 ? 167772160ULL : half);
        if (block < kOrnithLayers)
        {
            AddEntry(tensors, prefix + "attn_norm.weight", 25519168ULL);
        }
    }
    const std::pair<const char *, uint64_t> mtp_block[] = {
        {"attn_k.weight", 589824ULL},          {"attn_k_norm.weight", 1024ULL},
        {"attn_norm.weight", 8192ULL},         {"attn_output.weight", 4718592ULL},
        {"attn_q.weight", 9437184ULL},         {"attn_q_norm.weight", 1024ULL},
        {"attn_v.weight", 589824ULL},          {"ffn_down_shexp.weight", 589824ULL},
        {"ffn_gate_inp.weight", 2097152ULL},   {"ffn_gate_inp_shexp.weight", 8192ULL},
        {"ffn_gate_shexp.weight", 589824ULL},  {"ffn_up_shexp.weight", 589824ULL},
        {"nextn.eh_proj.weight", 4718592ULL},  {"nextn.enorm.weight", 8192ULL},
        {"nextn.hnorm.weight", 8192ULL},       {"nextn.shared_head_norm.weight", 8192ULL},
        {"post_attention_norm.weight", 8192ULL}};
    for (const auto &entry: mtp_block)
    {
        AddEntry(tensors, std::string("blk.40.") + entry.first, entry.second);
    }
    return tensors;
}

llama_moe::Inputs OrnithInputs(bool keep_mtp_block = false)
{
    const llama_moe::WeightLedger ledger =
        llama_moe::BuildWeightLedger(OrnithTensors(), kOrnithFileBlocks, 1, keep_mtp_block);
    llama_moe::Inputs in;
    in.n_layers = ledger.block_count;
    in.expert_count = 256;
    in.expert_bytes_per_layer = ledger.expert_bytes_per_layer;
    in.other_weight_bytes = ledger.other_weight_bytes;
    in.kv_bytes = 328 * kMiB;
    in.rs_bytes = 64 * kMiB;
    in.compute_bytes = 512 * kMiB;
    in.ckpt_bytes = 0;
    in.gpu_budget_bytes = 15078 * kMiB;
    in.safety_bytes = 768 * kMiB;
    return in;
}

std::string Describe(const llama_moe::Inputs &in, const llama_moe::Result &r)
{
    return llama_moe::DescribeLedger(in, r);
}

void TestOrnithAuto()
{
    llama_moe::Inputs in = OrnithInputs();
    const llama_moe::Result r = llama_moe::PlanCpuMoe(in);
    Check(r.ok, "ornith auto ok", Describe(in, r));
    Check(r.n_cpu_moe >= 12 && r.n_cpu_moe <= 14, "ornith auto N within 12..14", Describe(in, r));
    Check(r.n_cpu_moe == 13, "ornith auto N is 13 at 768 MiB safety", Describe(in, r));
    Check((r.gpu_bytes >> 20) == 13939, "ornith auto predicted GPU bytes are 13939 MiB", Describe(in, r));
    Check(r.gpu_bytes + in.safety_bytes <= in.gpu_budget_bytes, "ornith auto fits budget", Describe(in, r));
    Check(r.reason == "auto", "ornith auto reason", r.reason);

    if (r.n_cpu_moe > 0)
    {
        llama_moe::Inputs smaller = in;
        smaller.explicit_cpu_layers = r.n_cpu_moe - 1;
        const llama_moe::Result prev = llama_moe::PlanCpuMoe(smaller);
        Check(prev.gpu_bytes + in.safety_bytes > in.gpu_budget_bytes, "ornith auto N is minimal",
              Describe(smaller, prev));
    }
}

void TestOrnithExplicit()
{
    llama_moe::Inputs in = OrnithInputs();
    in.explicit_cpu_layers = 14;
    const llama_moe::Result r = llama_moe::PlanCpuMoe(in);
    Check(r.ok && r.n_cpu_moe == 14, "explicit 14 adopted", Describe(in, r));
    Check(r.reason == "explicit", "explicit 14 reason", r.reason);
    Check(r.cpu_bytes == 6128ULL * kMiB, "explicit 14 cpu expert bytes", std::to_string(r.cpu_bytes));
    const uint64_t predicted_opencl_buffer = r.gpu_bytes - in.kv_bytes - in.rs_bytes - in.compute_bytes;
    Check(predicted_opencl_buffer == 26 * kOrnithExpertBytes + kOrnithOtherOnGpu,
          "explicit 14 predicted OpenCL model buffer", std::to_string(predicted_opencl_buffer >> 20));
    Check((predicted_opencl_buffer >> 20) == 12603, "explicit 14 predicted OpenCL buffer matches log4 12603 MiB",
          std::to_string(predicted_opencl_buffer >> 20));

    in.explicit_cpu_layers = 0;
    const llama_moe::Result zero = llama_moe::PlanCpuMoe(in);
    Check(zero.ok && zero.n_cpu_moe == 0 && zero.cpu_bytes == 0, "explicit 0 adopted", Describe(in, zero));
    Check(zero.reason == "explicit_over_budget", "explicit 0 flagged over budget", zero.reason);

    in.explicit_cpu_layers = 99;
    const llama_moe::Result clamped = llama_moe::PlanCpuMoe(in);
    Check(clamped.ok && clamped.n_cpu_moe == static_cast<int>(kOrnithLayers), "explicit above layer count clamped",
          Describe(in, clamped));

    in.gpu_budget_bytes = 0;
    in.explicit_cpu_layers = 14;
    const llama_moe::Result unknown_budget = llama_moe::PlanCpuMoe(in);
    Check(unknown_budget.ok && unknown_budget.n_cpu_moe == 14 && unknown_budget.reason == "explicit",
          "explicit works without a known budget", Describe(in, unknown_budget));
}

void TestSafetySensitivity()
{
    llama_moe::Inputs in = OrnithInputs();
    in.safety_bytes = 512 * kMiB;
    Check(llama_moe::PlanCpuMoe(in).n_cpu_moe == 12, "safety 512 MiB gives N=12");
    in.safety_bytes = 1400 * kMiB;
    Check(llama_moe::PlanCpuMoe(in).n_cpu_moe == 14, "safety 1400 MiB gives N=14");
    in.safety_bytes = 1600 * kMiB;
    Check(llama_moe::PlanCpuMoe(in).n_cpu_moe == 15, "safety 1600 MiB gives N=15");
    in.safety_bytes = 706 * kMiB;
    Check(llama_moe::PlanCpuMoe(in).n_cpu_moe == 12, "safety 706 MiB still gives N=12");
    in.safety_bytes = 707 * kMiB;
    Check(llama_moe::PlanCpuMoe(in).n_cpu_moe == 13, "safety 707 MiB gives N=13");
}

void TestEveryLedgerTermCounts()
{
    const llama_moe::Inputs base = OrnithInputs();
    const int base_n = llama_moe::PlanCpuMoe(base).n_cpu_moe;

    llama_moe::Inputs with_ckpt = base;
    with_ckpt.ckpt_bytes = 1024 * kMiB;
    const llama_moe::Result ckpt = llama_moe::PlanCpuMoe(with_ckpt);
    Check(ckpt.ok && ckpt.n_cpu_moe == 15, "checkpoint bytes are charged to the GPU", Describe(with_ckpt, ckpt));

    llama_moe::Inputs with_kv = base;
    with_kv.kv_bytes += 1024 * kMiB;
    Check(llama_moe::PlanCpuMoe(with_kv).n_cpu_moe > base_n, "kv bytes are charged to the GPU");

    llama_moe::Inputs with_rs = base;
    with_rs.rs_bytes += 1024 * kMiB;
    Check(llama_moe::PlanCpuMoe(with_rs).n_cpu_moe > base_n, "recurrent state bytes are charged to the GPU");

    llama_moe::Inputs with_compute = base;
    with_compute.compute_bytes += 1024 * kMiB;
    Check(llama_moe::PlanCpuMoe(with_compute).n_cpu_moe > base_n, "compute buffer bytes are charged to the GPU");

    llama_moe::Inputs with_other = base;
    with_other.other_weight_bytes += 1024 * kMiB;
    Check(llama_moe::PlanCpuMoe(with_other).n_cpu_moe > base_n, "non expert weights are charged to the GPU");
}

void TestMonotoneInBudget()
{
    llama_moe::Inputs in = OrnithInputs();
    int previous = static_cast<int>(kOrnithLayers) + 1;
    bool monotone = true;
    int ok_count = 0;
    std::string detail;
    for (uint64_t budget = 2048; budget <= 40960; budget += 64)
    {
        in.gpu_budget_bytes = budget * kMiB;
        const llama_moe::Result r = llama_moe::PlanCpuMoe(in);
        if (!r.ok) continue;
        ++ok_count;
        if (r.n_cpu_moe > previous)
        {
            monotone = false;
            detail = "budget=" + std::to_string(budget) + " N=" + std::to_string(r.n_cpu_moe) +
                     " previous=" + std::to_string(previous);
        }
        previous = r.n_cpu_moe;
    }
    Check(ok_count > 100, "monotone sweep has feasible points", std::to_string(ok_count));
    Check(monotone, "N never grows when the budget grows", detail);

    in.gpu_budget_bytes = 64ULL * 1024 * kMiB;
    const llama_moe::Result roomy = llama_moe::PlanCpuMoe(in);
    Check(roomy.ok && roomy.n_cpu_moe == 0 && roomy.cpu_bytes == 0, "huge budget keeps every expert on GPU",
          Describe(in, roomy));
}

void TestNoFit()
{
    llama_moe::Inputs in = OrnithInputs();
    in.gpu_budget_bytes = 2048 * kMiB;
    const llama_moe::Result r = llama_moe::PlanCpuMoe(in);
    Check(!r.ok && r.reason == "no_fit", "all experts on CPU still too big gives ok=false", Describe(in, r));

    const uint64_t floor_need = in.other_weight_bytes + in.kv_bytes + in.rs_bytes + in.compute_bytes + in.safety_bytes;
    in.gpu_budget_bytes = floor_need;
    const llama_moe::Result exact = llama_moe::PlanCpuMoe(in);
    Check(exact.ok && exact.n_cpu_moe == static_cast<int>(kOrnithLayers), "exact fit with every expert on CPU",
          Describe(in, exact));
    in.gpu_budget_bytes = floor_need - 1;
    const llama_moe::Result below = llama_moe::PlanCpuMoe(in);
    Check(!below.ok, "one byte below the all-CPU floor does not fit", Describe(in, below));

    in.gpu_budget_bytes = 0;
    const llama_moe::Result unknown = llama_moe::PlanCpuMoe(in);
    Check(!unknown.ok && unknown.reason == "gpu_budget_unknown", "unknown budget gives ok=false",
          Describe(in, unknown));
}

void TestShapeGuards()
{
    llama_moe::Inputs dense = OrnithInputs();
    dense.expert_count = 0;
    dense.expert_bytes_per_layer.assign(dense.n_layers, 0);
    const llama_moe::Result d = llama_moe::PlanCpuMoe(dense);
    Check(!d.ok && d.reason == "not_moe", "dense model is not planned", Describe(dense, d));

    dense.explicit_cpu_layers = 14;
    Check(!llama_moe::PlanCpuMoe(dense).ok, "dense model ignores explicit layers too");

    llama_moe::Inputs mismatch = OrnithInputs();
    mismatch.expert_bytes_per_layer.pop_back();
    const llama_moe::Result m = llama_moe::PlanCpuMoe(mismatch);
    Check(!m.ok && m.reason == "layer_table_mismatch", "layer table length mismatch", Describe(mismatch, m));

    llama_moe::Inputs empty;
    empty.expert_count = 8;
    Check(!llama_moe::PlanCpuMoe(empty).ok, "empty layer table");
}

void TestUnevenLayers()
{
    llama_moe::Inputs in;
    in.n_layers = 6;
    in.expert_count = 64;
    in.expert_bytes_per_layer = {100 * kMiB, 200 * kMiB, 300 * kMiB, 400 * kMiB, 500 * kMiB, 600 * kMiB};
    in.other_weight_bytes = 1000 * kMiB;
    in.gpu_budget_bytes = 2500 * kMiB;
    in.safety_bytes = 0;
    const llama_moe::Result r = llama_moe::PlanCpuMoe(in);
    Check(r.ok && r.n_cpu_moe == 3, "uneven layers pick the first N", Describe(in, r));
    Check(r.cpu_bytes == 600 * kMiB, "uneven layers cpu bytes are the prefix sum", std::to_string(r.cpu_bytes >> 20));
    Check(r.gpu_bytes == 2500 * kMiB, "uneven layers gpu bytes are other plus suffix", std::to_string(r.gpu_bytes >> 20));
}

void TestLoadedBlockCount()
{
    Check(llama_moe::LoadedBlockCount(41, 1, false) == 40, "one nextn block is dropped without MTP");
    Check(llama_moe::LoadedBlockCount(41, 1, true) == 41, "nextn block is kept with MTP");
    Check(llama_moe::LoadedBlockCount(41, 0, false) == 41, "no nextn layers drops nothing");
    Check(llama_moe::LoadedBlockCount(41, 2, false) == 39, "two nextn blocks are dropped");
    Check(llama_moe::LoadedBlockCount(41, 41, false) == 41, "nextn equal to block count drops nothing");
    Check(llama_moe::LoadedBlockCount(41, 42, false) == 41, "nextn above block count drops nothing");
    Check(llama_moe::LoadedBlockCount(0, 1, false) == 0, "zero blocks stays zero");
    Check(llama_moe::LoadedBlockCount(1, 1, false) == 1, "single block is never dropped");
}

void TestBlockIndex()
{
    uint32_t block = 999;
    Check(llama_moe::ParseBlockIndex("blk.40.nextn.eh_proj.weight", &block) && block == 40, "index of MTP tensor");
    Check(llama_moe::ParseBlockIndex("blk.0.attn_norm.weight", &block) && block == 0, "index of block 0");
    Check(llama_moe::ParseBlockIndex("blk.7.ssm_a", nullptr), "index without out param");
    Check(!llama_moe::ParseBlockIndex("blk.12", &block), "index of truncated name rejected");
    Check(!llama_moe::ParseBlockIndex("token_embd.weight", &block), "embedding has no block index");
    Check(!llama_moe::ParseBlockIndex("output.weight", &block), "output has no block index");
    Check(!llama_moe::ParseBlockIndex("blk.x.attn_norm.weight", &block), "non numeric index rejected");
    Check(!llama_moe::ParseBlockIndex("blk..attn_norm.weight", &block), "empty index rejected");
    Check(!llama_moe::ParseBlockIndex("blk.1234567.attn_norm.weight", &block), "seven digit index rejected");
}

void TestWeightLedgerTrailingBlock()
{
    const std::vector<llama_moe::TensorEntry> tensors = OrnithTensors();
    uint64_t whole_file = 0;
    for (const llama_moe::TensorEntry &tensor: tensors)
    {
        whole_file += tensor.bytes;
    }
    Check(whole_file == 20404253184ULL, "fixture adds up to the real GGUF tensor bytes", std::to_string(whole_file));

    const llama_moe::WeightLedger dropped = llama_moe::BuildWeightLedger(tensors, kOrnithFileBlocks, 1, false);
    Check(dropped.block_count == kOrnithLayers, "trailing block is not planned", std::to_string(dropped.block_count));
    Check(dropped.unloaded_blocks == 1, "one block reported as unloaded", std::to_string(dropped.unloaded_blocks));
    Check(dropped.expert_bytes_per_layer.size() == kOrnithLayers, "expert table has no entry for the trailing block",
          std::to_string(dropped.expert_bytes_per_layer.size()));
    bool per_block_ok = dropped.expert_bytes_per_layer.size() == kOrnithLayers;
    uint64_t expert_sum = 0;
    for (size_t i = 0; per_block_ok && i < dropped.expert_bytes_per_layer.size(); ++i)
    {
        per_block_ok = dropped.expert_bytes_per_layer[i] == OrnithBlockExpertBytes(static_cast<uint32_t>(i));
        expert_sum += dropped.expert_bytes_per_layer[i];
    }
    Check(per_block_ok, "per block expert bytes match the real table");
    Check(expert_sum == kOrnithExpertTotalLoaded, "loaded expert bytes exclude the MTP block", std::to_string(expert_sum));
    Check(dropped.other_weight_bytes == kOrnithOtherOnGpu, "GPU side non expert bytes exclude the MTP block",
          std::to_string(dropped.other_weight_bytes));

    const llama_moe::WeightLedger kept = llama_moe::BuildWeightLedger(tensors, kOrnithFileBlocks, 1, true);
    Check(kept.block_count == kOrnithFileBlocks && kept.unloaded_blocks == 0, "MTP keeps every block");
    Check(kept.expert_bytes_per_layer.size() == kOrnithFileBlocks &&
              kept.expert_bytes_per_layer.back() == kOrnithExpertBytes,
          "MTP keeps the trailing block experts");
    Check(kept.other_weight_bytes == kOrnithOtherWithMtpBlock, "MTP keeps the trailing block non expert bytes",
          std::to_string(kept.other_weight_bytes));
    Check(kept.other_weight_bytes - dropped.other_weight_bytes == kOrnithMtpBlockOtherBytes,
          "MTP block non expert weight is 22.86 MiB", std::to_string(kept.other_weight_bytes - dropped.other_weight_bytes));

    const llama_moe::WeightLedger no_nextn = llama_moe::BuildWeightLedger(tensors, kOrnithFileBlocks, 0, false);
    Check(no_nextn.block_count == kOrnithFileBlocks && no_nextn.unloaded_blocks == 0 &&
              no_nextn.other_weight_bytes == kOrnithOtherWithMtpBlock,
          "a file without nextn layers is accounted whole");

    const llama_moe::WeightLedger tied =
        llama_moe::BuildWeightLedger(OrnithTensors(false), kOrnithFileBlocks, 1, false);
    Check(tied.other_weight_bytes == kOrnithOtherOnGpu - 417177600ULL + 286064640ULL,
          "tied embeddings keep token_embd on the GPU side", std::to_string(tied.other_weight_bytes));

    const llama_moe::WeightLedger empty = llama_moe::BuildWeightLedger({}, 0, 0, false);
    Check(empty.block_count == 0 && empty.expert_bytes_per_layer.empty() && empty.other_weight_bytes == 0,
          "empty tensor list gives an empty ledger");
}

void TestPlanWithTrailingBlock()
{
    const llama_moe::Inputs dropped = OrnithInputs(false);
    const llama_moe::Result r = llama_moe::PlanCpuMoe(dropped);
    Check(dropped.n_layers == kOrnithLayers, "planner sees 40 layers without MTP", Describe(dropped, r));
    Check(r.ok && r.n_cpu_moe == 13 && (r.gpu_bytes >> 20) == 13939,
          "without MTP the auto N is 13 with 13939 MiB on the GPU", Describe(dropped, r));
    Check(Describe(dropped, r).find("layers=40 ") != std::string::npos, "ledger line shows 40 layers",
          Describe(dropped, r));

    llama_moe::Inputs twelve = dropped;
    twelve.explicit_cpu_layers = 12;
    const llama_moe::Result r12 = llama_moe::PlanCpuMoe(twelve);
    Check((r12.gpu_bytes >> 20) == 14371 && r12.reason == "explicit_over_budget",
          "N=12 needs 14371 MiB and does not fit with the default safety", Describe(twelve, r12));

    const llama_moe::Inputs kept = OrnithInputs(true);
    const llama_moe::Result rk = llama_moe::PlanCpuMoe(kept);
    Check(kept.n_layers == kOrnithFileBlocks, "planner sees 41 layers with MTP", Describe(kept, rk));
    Check(rk.ok && rk.n_cpu_moe == 14 && (rk.gpu_bytes >> 20) == 13962,
          "with MTP the trailing block is charged: N=14 and 13962 MiB", Describe(kept, rk));
}

void TestTensorNames()
{
    uint32_t layer = 999;
    Check(llama_moe::ParseRoutedExpertTensor("blk.0.ffn_up_exps.weight", &layer) && layer == 0, "name up_exps layer 0");
    Check(llama_moe::ParseRoutedExpertTensor("blk.13.ffn_gate_up_exps.weight", &layer) && layer == 13,
          "name gate_up_exps layer 13");
    Check(llama_moe::ParseRoutedExpertTensor("blk.40.ffn_down_exps.weight", &layer) && layer == 40,
          "name down_exps layer 40 (MTP block)");
    Check(llama_moe::ParseRoutedExpertTensor("blk.5.ffn_gate_chexps.weight", nullptr), "name chexps without out param");
    Check(llama_moe::ParseRoutedExpertTensor("blk.7.ffn_up_exps", &layer) && layer == 7, "name without suffix");
    Check(!llama_moe::ParseRoutedExpertTensor("blk.5.ffn_up_shexp.weight", &layer), "shared expert is not routed");
    Check(!llama_moe::ParseRoutedExpertTensor("blk.5.ffn_gate_inp.weight", &layer), "router is not an expert tensor");
    Check(!llama_moe::ParseRoutedExpertTensor("blk.5.ffn_up_exps_extra.weight", &layer), "name with extra suffix rejected");
    Check(!llama_moe::ParseRoutedExpertTensor("blk.x.ffn_up_exps.weight", &layer), "non numeric layer rejected");
    Check(!llama_moe::ParseRoutedExpertTensor("blk..ffn_up_exps.weight", &layer), "empty layer rejected");
    Check(!llama_moe::ParseRoutedExpertTensor("blk.7.ffn_up.weight", &layer), "dense ffn rejected");
    Check(!llama_moe::ParseRoutedExpertTensor("token_embd.weight", &layer), "embedding rejected");
    Check(!llama_moe::ParseRoutedExpertTensor("blk.12", &layer), "truncated name rejected");
    Check(!llama_moe::ParseRoutedExpertTensor("", &layer), "empty name rejected");
}

void TestUserOverrides()
{
    Check(!llama_moe::UserOverridesPlacement({}), "no extra args");
    Check(!llama_moe::UserOverridesPlacement({"--temp", "0.6", "--top-k", "20", "--top-p", "0.95", "--min-p", "0"}),
          "sampling args do not override placement");
    Check(llama_moe::UserOverridesPlacement({"-ngl", "99", "-ncmoe", "14"}), "log4 extra args override placement");
    Check(llama_moe::UserOverridesPlacement({"-ncmoe", "14"}), "short n-cpu-moe");
    Check(llama_moe::UserOverridesPlacement({"--n-cpu-moe", "12"}), "long n-cpu-moe");
    Check(llama_moe::UserOverridesPlacement({"--n-cpu-moe=12"}), "n-cpu-moe with equals sign");
    Check(llama_moe::UserOverridesPlacement({"-cmoe"}), "short cpu-moe");
    Check(llama_moe::UserOverridesPlacement({"--cpu-moe"}), "long cpu-moe");
    Check(llama_moe::UserOverridesPlacement({"-ot", "blk[.]1[.]ffn_up_exps=CPU"}), "override-tensor short");
    Check(llama_moe::UserOverridesPlacement({"--override-tensor", "x=CPU"}), "override-tensor long");
    Check(llama_moe::UserOverridesPlacement({"--temp", "0.6", "-ngl", "20"}), "ngl after other args");
    Check(llama_moe::UserOverridesPlacement({"--gpu-layers", "20"}), "long gpu-layers");
    Check(llama_moe::UserOverridesPlacement({"--n-gpu-layers=20"}), "n-gpu-layers with equals sign");
}

void TestLedgerText()
{
    llama_moe::Inputs in = OrnithInputs();
    const llama_moe::Result r = llama_moe::PlanCpuMoe(in);
    const std::string text = llama_moe::DescribeLedger(in, r);
    Check(text.find("[MoePlacement]") == 0, "ledger starts with tag", text);
    Check(text.find("layers=40 ") != std::string::npos, "ledger carries the planned layer count", text);
    Check(text.find("n_cpu_moe=13") != std::string::npos, "ledger carries N", text);
    Check(text.find("budget=15078MiB") != std::string::npos, "ledger carries budget", text);
    Check(text.find("reason=auto") != std::string::npos, "ledger carries reason", text);
}

llama_moe::Inputs OrnithMtpInputs(int n_max)
{
    llama_moe::Inputs in = OrnithInputs(true);
    llama_moe::ApplyMtpLedgerTerms(in, n_max);
    return in;
}

void TestMtpLedgerTerms()
{
    const llama_moe::Inputs base = OrnithInputs(true);

    const llama_moe::Inputs two = OrnithMtpInputs(2);
    Check(two.rs_bytes == 3 * base.rs_bytes, "n_max=2 triples the recurrent state (1 + n_rs_seq rows)",
          std::to_string(two.rs_bytes >> 20));
    Check(two.kv_bytes == base.kv_bytes + base.kv_bytes / llama_moe::kMtpKvFractionDivisor,
          "MTP adds its own KV share", std::to_string(two.kv_bytes >> 20));
    Check(two.compute_bytes == base.compute_bytes + base.compute_bytes / llama_moe::kMtpComputeFractionDivisor,
          "MTP adds its own compute buffer share", std::to_string(two.compute_bytes >> 20));
    Check(two.other_weight_bytes == base.other_weight_bytes && two.expert_bytes_per_layer == base.expert_bytes_per_layer &&
              two.gpu_budget_bytes == base.gpu_budget_bytes && two.safety_bytes == base.safety_bytes,
          "MTP terms touch only rs, kv and compute");

    const llama_moe::Inputs three = OrnithMtpInputs(3);
    Check(three.rs_bytes == 4 * base.rs_bytes, "n_max=3 quadruples the recurrent state",
          std::to_string(three.rs_bytes >> 20));
    const llama_moe::Inputs one = OrnithMtpInputs(1);
    Check(one.rs_bytes == 2 * base.rs_bytes, "n_max=1 doubles the recurrent state", std::to_string(one.rs_bytes >> 20));

    const llama_moe::Inputs zero = OrnithMtpInputs(0);
    const llama_moe::Inputs negative = OrnithMtpInputs(-5);
    Check(zero.rs_bytes == base.rs_bytes && negative.rs_bytes == base.rs_bytes,
          "non positive n_max keeps the recurrent state", std::to_string(negative.rs_bytes >> 20));

    const llama_moe::Result r_base = llama_moe::PlanCpuMoe(base);
    const llama_moe::Result r_two = llama_moe::PlanCpuMoe(two);
    const llama_moe::Result r_three = llama_moe::PlanCpuMoe(three);
    Check(r_base.ok && r_base.n_cpu_moe == 14, "MTP block charged without MTP terms gives N=14", Describe(base, r_base));
    Check(r_two.ok && r_two.n_cpu_moe == 14 && (r_two.gpu_bytes >> 20) == 14300,
          "n_max=2: N=14 and 14300 MiB, only about 10 MiB under the budget", Describe(two, r_two));
    Check(r_three.ok && r_three.n_cpu_moe == 15, "n_max=3: N=15", Describe(three, r_three));
    Check(r_two.n_cpu_moe >= r_base.n_cpu_moe && r_three.n_cpu_moe >= r_two.n_cpu_moe,
          "MTP terms never lower N and grow with n_max");
    Check(r_two.gpu_bytes + two.safety_bytes <= two.gpu_budget_bytes, "n_max=2 fits the budget", Describe(two, r_two));

    llama_moe::Inputs explicit_in = OrnithMtpInputs(2);
    explicit_in.explicit_cpu_layers = 13;
    const llama_moe::Result r_explicit = llama_moe::PlanCpuMoe(explicit_in);
    Check(r_explicit.ok && r_explicit.n_cpu_moe == 13 && r_explicit.reason == "explicit_over_budget",
          "explicit N=13 with MTP is flagged over budget", Describe(explicit_in, r_explicit));
}

int FirstGpuLayer(uint32_t file_block_count, int n_gpu_layers)
{
    const int start = static_cast<int>(file_block_count) + 1 - n_gpu_layers;
    return start > 0 ? start : 0;
}

void TestWholeLayerPlacement()
{
    const llama_moe::Result r = llama_moe::PlanCpuMoe(OrnithInputs());
    Check(r.ok && r.n_cpu_moe == 13, "whole layer: planner N is 13", Describe(OrnithInputs(), r));
    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, r.n_cpu_moe) == 29,
          "whole layer: N=13 on 41 file blocks gives ngl 29 (the old -ngl 29 layout)");
    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, 14) == 28, "whole layer: N=14 gives ngl 28");
    Check(llama_moe::WholeLayerGpuLayers(kOrnithLayers, 14) == 27,
          "whole layer: the formula follows the block count it is given");

    bool every_n_keeps_exactly_n_layers_on_cpu = true;
    for (int n = 1; n < static_cast<int>(kOrnithFileBlocks); ++n)
    {
        const int ngl = llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, n);
        if (ngl <= 0 || FirstGpuLayer(kOrnithFileBlocks, ngl) != n)
        {
            every_n_keeps_exactly_n_layers_on_cpu = false;
        }
    }
    Check(every_n_keeps_exactly_n_layers_on_cpu,
          "whole layer: llama.cpp's first GPU layer (n_layer_all + 1 - ngl) equals N for every N");

    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, 0) == -1, "whole layer: N=0 means all on GPU, not applicable");
    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, -1) == -1, "whole layer: negative N not applicable");
    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, static_cast<int>(kOrnithFileBlocks)) == -1,
          "whole layer: N equal to the block count not applicable");
    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, static_cast<int>(kOrnithFileBlocks) + 5) == -1,
          "whole layer: N above the block count not applicable");
    Check(llama_moe::WholeLayerGpuLayers(kOrnithFileBlocks, static_cast<int>(kOrnithFileBlocks) - 1) == 2,
          "whole layer: N one below the block count keeps two GPU slots");
    Check(llama_moe::WholeLayerGpuLayers(0, 3) == -1, "whole layer: unknown block count not applicable");
}

void TestPlacementMode()
{
    Check(llama_moe::IsWholeLayerMode("layers"), "mode layers is whole layer");
    Check(!llama_moe::IsWholeLayerMode("experts"), "mode experts is the default");
    Check(!llama_moe::IsWholeLayerMode(""), "empty mode is the default");
    Check(!llama_moe::IsWholeLayerMode("Layers"), "mode is case sensitive");
    Check(!llama_moe::IsWholeLayerMode("layer"), "unknown mode is the default");
}
}

int main()
{
    TestOrnithAuto();
    TestOrnithExplicit();
    TestSafetySensitivity();
    TestEveryLedgerTermCounts();
    TestMonotoneInBudget();
    TestNoFit();
    TestShapeGuards();
    TestUnevenLayers();
    TestLoadedBlockCount();
    TestBlockIndex();
    TestWeightLedgerTrailingBlock();
    TestPlanWithTrailingBlock();
    TestTensorNames();
    TestUserOverrides();
    TestLedgerText();
    TestMtpLedgerTerms();
    TestWholeLayerPlacement();
    TestPlacementMode();
    std::cout << g_total << " checks, " << g_failures << " failures\n";
    return g_failures == 0 ? 0 : 1;
}
