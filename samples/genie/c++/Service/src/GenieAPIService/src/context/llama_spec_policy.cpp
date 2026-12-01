//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "llama_spec_policy.h"

namespace llama_spec
{
namespace
{
const char *const kDraftFreeTypes[] = {"draft-mtp", "ngram-simple", "ngram-map-k", "ngram-map-k4v", "ngram-mod",
                                       "ngram-cache"};

std::string Trim(const std::string &text)
{
    const char *const blanks = " \t\r\n";
    const size_t first = text.find_first_not_of(blanks);
    if (first == std::string::npos)
    {
        return std::string();
    }
    const size_t last = text.find_last_not_of(blanks);
    return text.substr(first, last - first + 1);
}

bool IsDraftFreeToken(const std::string &token)
{
    for (const char *known: kDraftFreeTypes)
    {
        if (token == known)
        {
            return true;
        }
    }
    return false;
}
}

std::vector<std::string> SplitSpecTypes(const std::string &spec_type)
{
    std::vector<std::string> tokens;
    size_t begin = 0;
    while (begin <= spec_type.size())
    {
        size_t end = spec_type.find(',', begin);
        if (end == std::string::npos)
        {
            end = spec_type.size();
        }
        const std::string token = Trim(spec_type.substr(begin, end - begin));
        if (!token.empty())
        {
            tokens.push_back(token);
        }
        begin = end + 1;
    }
    return tokens;
}

bool IsDraftFreeSpecType(const std::string &spec_type)
{
    const std::vector<std::string> tokens = SplitSpecTypes(spec_type);
    if (tokens.empty())
    {
        return false;
    }
    for (const std::string &token: tokens)
    {
        if (!IsDraftFreeToken(token))
        {
            return false;
        }
    }
    return true;
}

bool SpecTypeContains(const std::string &spec_type, const std::string &name)
{
    for (const std::string &token: SplitSpecTypes(spec_type))
    {
        if (token == name)
        {
            return true;
        }
    }
    return false;
}

SpecMode ResolveSpecMode(bool present, const std::string &draft_path, const std::string &spec_type)
{
    SpecMode mode;
    mode.draft_file = present && !draft_path.empty();
    mode.draft_free = present && draft_path.empty() && IsDraftFreeSpecType(spec_type);
    mode.mtp = mode.draft_free && SpecTypeContains(spec_type, "draft-mtp");
    return mode;
}

int DraftFreeNMax(int configured_n_max)
{
    return configured_n_max > 0 ? configured_n_max : kLlamaDefaultDraftNMax;
}

std::vector<std::string> BuildDraftFreeArgs(const std::string &spec_type, int n_max, double p_min,
                                            int ngram_mod_n_min, int ngram_mod_n_match)
{
    std::string joined;
    for (const std::string &token: SplitSpecTypes(spec_type))
    {
        joined += (joined.empty() ? "" : ",") + token;
    }
    std::vector<std::string> args = {"--spec-type", joined};
    if (n_max > 0)
    {
        args.insert(args.end(), {"--spec-draft-n-max", std::to_string(n_max)});
    }
    if (p_min > 0.0)
    {
        args.insert(args.end(), {"--spec-draft-p-min", std::to_string(p_min)});
    }
    if (SpecTypeContains(spec_type, "ngram-mod"))
    {
        if (ngram_mod_n_min >= 0)
        {
            args.insert(args.end(), {"--spec-ngram-mod-n-min", std::to_string(ngram_mod_n_min)});
        }
        if (ngram_mod_n_match >= 0)
        {
            args.insert(args.end(), {"--spec-ngram-mod-n-match", std::to_string(ngram_mod_n_match)});
        }
    }
    return args;
}
}
