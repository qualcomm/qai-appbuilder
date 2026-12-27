//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef TOKEN_SPLIT_BOUNDARY_H
#define TOKEN_SPLIT_BOUNDARY_H

#include <llama.h>
#include <algorithm>
#include <string>
#include <string_view>
#include <vector>

struct TokenSplitBoundary
{
    bool enabled = false;
    std::vector<std::string> straddling;
    std::vector<std::string> lstrip;

    static TokenSplitBoundary Build(const llama_model *model)
    {
        TokenSplitBoundary result;
        const llama_vocab *vocab = llama_model_get_vocab(model);
        char value[64] = {0};
        if (llama_vocab_type(vocab) != LLAMA_VOCAB_TYPE_BPE
            || llama_model_meta_val_str(model, "tokenizer.ggml.model", value, sizeof(value)) < 0
            || std::string_view(value) != "gpt2"
            || llama_model_meta_val_str(model, "tokenizer.ggml.pre", value, sizeof(value)) < 0)
        {
            return result;
        }
        const std::string_view pre(value);
        if (pre != "qwen2" && pre != "qwen35" && pre != "gpt-4o")
        {
            return result;
        }

        const int32_t n_tokens = llama_vocab_n_tokens(vocab);
        for (llama_token id = 0; id < n_tokens; ++id)
        {
            const int attr = llama_vocab_get_attr(vocab, id);
            if (!(attr & (LLAMA_TOKEN_ATTR_CONTROL | LLAMA_TOKEN_ATTR_USER_DEFINED | LLAMA_TOKEN_ATTR_UNKNOWN)))
            {
                continue;
            }
            const std::string text = llama_vocab_get_text(vocab, id);
            if (text.empty())
            {
                continue;
            }
            if (attr & LLAMA_TOKEN_ATTR_LSTRIP)
            {
                result.lstrip.push_back(text);
            }
            if (std::string_view(text).substr(0, text.size() - 1).find_first_of("\r\n") != std::string_view::npos)
            {
                result.straddling.push_back(text);
            }
        }
        result.enabled = true;
        return result;
    }

    static bool MayOverlap(std::string_view tail, std::string_view rest)
    {
        const size_t n = std::min(tail.size(), rest.size());
        return tail.substr(0, n) == rest.substr(0, n);
    }

    bool CanSplit(std::string_view head, std::string_view tail) const
    {
        if (!enabled || head.empty() || tail.empty() || head.back() != '\n')
        {
            return false;
        }
        const unsigned char first = static_cast<unsigned char>(tail.front());
        if (first <= 0x20 || first == '/' || first == 0xC2 || first == 0xE1 || first == 0xE2 || first == 0xE3)
        {
            return false;
        }
        for (const auto &token : lstrip)
        {
            if (MayOverlap(tail, token))
            {
                return false;
            }
        }
        for (const std::string_view token : straddling)
        {
            for (size_t k = 1; k < token.size() && k <= head.size(); ++k)
            {
                if ((token[k - 1] == '\n' || token[k - 1] == '\r')
                    && head.substr(head.size() - k) == token.substr(0, k)
                    && MayOverlap(tail, token.substr(k)))
                {
                    return false;
                }
            }
        }
        return true;
    }
};

#endif
