//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "llama_spec_policy.h"
#include "llama_speculative_config.h"

#include <iostream>
#include <string>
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

std::string Join(const std::vector<std::string> &items)
{
    std::string text;
    for (const std::string &item: items)
    {
        text += (text.empty() ? "" : " ") + item;
    }
    return text;
}

bool Has(const std::vector<std::string> &items, const std::string &value)
{
    for (const std::string &item: items)
    {
        if (item == value) return true;
    }
    return false;
}

void TestSplit()
{
    Check(llama_spec::SplitSpecTypes("draft-mtp") == std::vector<std::string>{"draft-mtp"}, "split single type");
    Check(llama_spec::SplitSpecTypes(" ngram-mod , draft-mtp ") ==
              std::vector<std::string>({"ngram-mod", "draft-mtp"}),
          "split trims blanks and keeps order");
    Check(llama_spec::SplitSpecTypes("").empty(), "split empty string");
    Check(llama_spec::SplitSpecTypes(" , ,").empty(), "split only separators");
    Check(llama_spec::SplitSpecTypes("draft-dflash,ngram-mod").size() == 2, "split the DFlash default combination");
}

void TestDraftFreeTypes()
{
    for (const char *type: {"draft-mtp", "ngram-simple", "ngram-map-k", "ngram-map-k4v", "ngram-mod", "ngram-cache",
                            "draft-mtp,ngram-mod", "ngram-mod,draft-mtp", " draft-mtp , ngram-mod "})
    {
        Check(llama_spec::IsDraftFreeSpecType(type), std::string("draft free: ") + type);
    }
    for (const char *type: {"", " ", "none", "draft-simple", "draft-eagle3", "draft-dflash", "draft-dflash2",
                            "draft-dspark", "draft-dflash,ngram-mod", "draft-mtp,draft-dflash", "Draft-MTP",
                            "draft_mtp", "mtp", "ngram", "draft-mtp;ngram-mod"})
    {
        Check(!llama_spec::IsDraftFreeSpecType(type), std::string("needs a draft file or invalid: '") + type + "'");
    }
}

void TestContains()
{
    Check(llama_spec::SpecTypeContains("draft-mtp,ngram-mod", "ngram-mod"), "contains second token");
    Check(llama_spec::SpecTypeContains("draft-mtp,ngram-mod", "draft-mtp"), "contains first token");
    Check(!llama_spec::SpecTypeContains("ngram-mod-x", "ngram-mod"), "no prefix match");
    Check(!llama_spec::SpecTypeContains("", "draft-mtp"), "empty contains nothing");
}

void TestResolveMode()
{
    const llama_spec::SpecMode absent = llama_spec::ResolveSpecMode(false, "", "draft-mtp");
    Check(!absent.draft_file && !absent.draft_free && !absent.mtp, "no draft_model block: nothing requested");

    const llama_spec::SpecMode mtp = llama_spec::ResolveSpecMode(true, "", "draft-mtp");
    Check(!mtp.draft_file && mtp.draft_free && mtp.mtp, "spec_type only: draft free MTP");

    const llama_spec::SpecMode ngram = llama_spec::ResolveSpecMode(true, "", "ngram-mod");
    Check(!ngram.draft_file && ngram.draft_free && !ngram.mtp, "spec_type ngram-mod: draft free without MTP");

    const llama_spec::SpecMode combo = llama_spec::ResolveSpecMode(true, "", "draft-mtp,ngram-mod");
    Check(combo.draft_free && combo.mtp, "draft-mtp,ngram-mod: draft free with MTP");

    const llama_spec::SpecMode dflash = llama_spec::ResolveSpecMode(true, "dflash2.gguf", "draft-dflash");
    Check(dflash.draft_file && !dflash.draft_free && !dflash.mtp, "path plus draft-dflash: the legacy draft file mode");

    const llama_spec::SpecMode dflash_no_type = llama_spec::ResolveSpecMode(true, "dflash2.gguf", "");
    Check(dflash_no_type.draft_file && !dflash_no_type.draft_free, "path without spec_type: the legacy draft file mode");

    const llama_spec::SpecMode path_wins = llama_spec::ResolveSpecMode(true, "head.gguf", "draft-mtp");
    Check(path_wins.draft_file && !path_wins.draft_free && !path_wins.mtp, "a path always selects the legacy mode");

    const llama_spec::SpecMode half = llama_spec::ResolveSpecMode(true, "", "");
    Check(!half.draft_file && !half.draft_free && !half.mtp, "empty draft_model block stays non speculative");

    const llama_spec::SpecMode needs_file = llama_spec::ResolveSpecMode(true, "", "draft-dflash");
    Check(!needs_file.draft_file && !needs_file.draft_free, "draft-dflash without a path stays non speculative");
}

void TestLegacyGatingUnchanged()
{
    const char *const paths[] = {"", "dflash2.gguf", "sub/dir/head.gguf"};
    const char *const types[] = {"",
                                 "draft-dflash",
                                 "draft-dflash,ngram-mod",
                                 "draft-mtp",
                                 "ngram-mod",
                                 "draft-mtp,ngram-mod",
                                 "draft-simple",
                                 "bogus"};
    int combos = 0;
    int mismatches = 0;
    int free_with_path = 0;
    int cleared_legacy = 0;
    for (const bool present: {false, true})
    {
        for (const char *path: paths)
        {
            for (const char *type: types)
            {
                ++combos;
                const bool legacy_requested = present && std::string(path).size() > 0;
                const llama_spec::SpecMode mode = llama_spec::ResolveSpecMode(present, path, type);
                if (mode.draft_file != legacy_requested) ++mismatches;
                if (std::string(path).size() > 0 && mode.draft_free) ++free_with_path;

                llama_speculative::DraftModelConfig config;
                config.present = present;
                config.path = path;
                config.spec_type = type;
                config.ClearDraftFree();
                if (!mode.draft_free && config.present != present) ++cleared_legacy;
                if (mode.draft_free && config.present) ++cleared_legacy;
            }
        }
    }
    Check(combos == 48, "grid covers every combination", std::to_string(combos));
    Check(mismatches == 0, "draft_file equals the old 'present && !path.empty()' for every combination",
          std::to_string(mismatches));
    Check(free_with_path == 0, "no configuration with a path is ever draft free", std::to_string(free_with_path));
    Check(cleared_legacy == 0, "ClearDraftFree changes only draft free configurations", std::to_string(cleared_legacy));
}

void TestConfigMethods()
{
    llama_speculative::DraftModelConfig qwen;
    qwen.present = true;
    qwen.path = "dflash2.gguf";
    qwen.spec_type = "draft-dflash";
    qwen.ClearDraftFree();
    Check(qwen.present && qwen.mode().draft_file, "Qwen3.8 style config keeps its declaration");

    llama_speculative::DraftModelConfig ornith;
    ornith.present = true;
    ornith.spec_type = "draft-mtp";
    ornith.spec_draft_n_max = 2;
    Check(ornith.mode().draft_free && ornith.mode().mtp, "Ornith style config is draft free MTP");
    ornith.ClearDraftFree();
    Check(!ornith.present, "ClearDraftFree hides the declaration from the draft file policies");
    Check(!ornith.mode().draft_free && !ornith.mode().draft_file, "a cleared config requests nothing");

    llama_speculative::DraftModelConfig half;
    half.present = true;
    half.ClearDraftFree();
    Check(half.present, "an empty draft_model block keeps its legacy treatment");
}

void TestDraftFreeNMax()
{
    Check(llama_spec::DraftFreeNMax(0) == 3, "unset n_max resolves to the llama.cpp default");
    Check(llama_spec::DraftFreeNMax(-4) == 3, "negative n_max resolves to the llama.cpp default");
    Check(llama_spec::DraftFreeNMax(1) == 1 && llama_spec::DraftFreeNMax(2) == 2 && llama_spec::DraftFreeNMax(5) == 5,
          "configured n_max is kept");
}

void TestBuildArgs()
{
    const std::vector<std::string> mtp = llama_spec::BuildDraftFreeArgs("draft-mtp", 2, 0.0, -1, 16);
    Check(mtp == std::vector<std::string>({"--spec-type", "draft-mtp", "--spec-draft-n-max", "2"}),
          "draft-mtp with n_max=2", Join(mtp));

    const std::vector<std::string> mtp_default = llama_spec::BuildDraftFreeArgs("draft-mtp", 0, 0.0, -1, 16);
    Check(mtp_default == std::vector<std::string>({"--spec-type", "draft-mtp"}), "unset n_max is not passed",
          Join(mtp_default));

    const std::vector<std::string> pmin = llama_spec::BuildDraftFreeArgs("draft-mtp", 3, 0.5, -1, 16);
    Check(pmin == std::vector<std::string>({"--spec-type", "draft-mtp", "--spec-draft-n-max", "3",
                                            "--spec-draft-p-min", "0.500000"}),
          "p_min is passed only when positive", Join(pmin));

    const std::vector<std::string> ngram = llama_spec::BuildDraftFreeArgs("ngram-mod", 0, 0.0, -1, 16);
    Check(ngram == std::vector<std::string>({"--spec-type", "ngram-mod", "--spec-ngram-mod-n-match", "16"}),
          "ngram-mod passes n_match", Join(ngram));

    const std::vector<std::string> ngram_min = llama_spec::BuildDraftFreeArgs("ngram-mod", 4, 0.0, 8, 12);
    Check(ngram_min == std::vector<std::string>({"--spec-type", "ngram-mod", "--spec-draft-n-max", "4",
                                                 "--spec-ngram-mod-n-min", "8", "--spec-ngram-mod-n-match", "12"}),
          "ngram-mod passes n_min before n_match", Join(ngram_min));

    const std::vector<std::string> mtp_with_ngram_keys = llama_spec::BuildDraftFreeArgs("draft-mtp", 2, 0.0, 8, 12);
    Check(!Has(mtp_with_ngram_keys, "--spec-ngram-mod-n-min") && !Has(mtp_with_ngram_keys, "--spec-ngram-mod-n-match"),
          "ngram-mod keys are not passed to a type list without ngram-mod", Join(mtp_with_ngram_keys));

    const std::vector<std::string> combo = llama_spec::BuildDraftFreeArgs(" draft-mtp , ngram-mod ", 2, 0.0, -1, 16);
    Check(combo.size() >= 2 && combo[1] == "draft-mtp,ngram-mod", "type list is normalised", Join(combo));
    Check(Has(combo, "--spec-ngram-mod-n-match"), "ngram-mod inside a list still passes n_match", Join(combo));

    for (const char *type: {"draft-mtp", "ngram-mod", "draft-mtp,ngram-mod"})
    {
        const std::vector<std::string> args = llama_spec::BuildDraftFreeArgs(type, 3, 0.25, 8, 12);
        const bool leaks = Has(args, "-md") || Has(args, "--temp") || Has(args, "--top-k") || Has(args, "--top-p") ||
                           Has(args, "--samplers") || Has(args, "-ngld") || Has(args, "-fitt") || Has(args, "-ngl");
        Check(!leaks, std::string("draft free args never carry a draft file, sampling, fit or layer flags: ") + type,
              Join(args));
    }
}
}

int main()
{
    TestSplit();
    TestDraftFreeTypes();
    TestContains();
    TestResolveMode();
    TestLegacyGatingUnchanged();
    TestConfigMethods();
    TestDraftFreeNMax();
    TestBuildArgs();
    std::cout << g_total << " checks, " << g_failures << " failures\n";
    return g_failures == 0 ? 0 : 1;
}
