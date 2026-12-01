//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef LLAMA_SPEC_POLICY_H
#define LLAMA_SPEC_POLICY_H

#include <string>
#include <vector>

namespace llama_spec
{
constexpr int kLlamaDefaultDraftNMax = 3;

struct SpecMode
{
    bool draft_file = false;
    bool draft_free = false;
    bool mtp = false;
};

std::vector<std::string> SplitSpecTypes(const std::string &spec_type);

bool IsDraftFreeSpecType(const std::string &spec_type);

bool SpecTypeContains(const std::string &spec_type, const std::string &name);

SpecMode ResolveSpecMode(bool present, const std::string &draft_path, const std::string &spec_type);

int DraftFreeNMax(int configured_n_max);

std::vector<std::string> BuildDraftFreeArgs(const std::string &spec_type, int n_max, double p_min,
                                            int ngram_mod_n_min, int ngram_mod_n_match);
}

#endif
