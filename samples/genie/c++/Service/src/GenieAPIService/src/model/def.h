//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef MODEL_TYPE_H
#define MODEL_TYPE_H

#include "base_enum.h"
#include <memory>
#include <cstdlib>
#include <vector>
#include <string>
#include <unordered_map>

const int DEFAULT_CONTEXT_SIZE = 4096;

inline bool AttnOnlyEvictEnabled()
{
    static const bool enabled = []
    {
        const char *v = std::getenv("GENIE_ATTN_EVICT");
        return v != nullptr && v[0] == '1';
    }();
    return enabled;
}

namespace ToolCallXml
{
struct ToolSchemaIndex;
}

struct ModelInput
{
    std::string system_;
    std::string text_;
    std::string rethink_text_;
    std::string image_;
    std::string audio_;
    std::shared_ptr<const ToolCallXml::ToolSchemaIndex> tool_schema_;
    std::string agent_type_ = "sub";
    int think_time_budget_s_ = 0;
    int think_min_tokens_ = 0;
    int think_max_tokens_ = 0;
    int think_ctx_reserve_ = 0;

    bool think_force_min_floor_ = false;

    bool skip_checkpoint_save_ = false;

    size_t prefix_ckpt_hint_bytes_ = 0;
};

struct PromptType : public BaseEnum
{
    using BaseEnum::operator=;
    enum
    {
        General,
        Harmony,
        Unknown
    };

    constexpr const char *to_string() noexcept
    {
        switch (v_)
        {
            case General:
                return "General";
            case Harmony:
                return "Harmony";
            default:
                return "Unknown";
        }
    }
};

struct ModelType : public BaseEnum
{
    using BaseEnum::operator=;
    enum
    {
        Unknown,
        Text = 1,
        Vision = 1 << 1,
        Audio = 1 << 2,
    };

    std::string to_string() const
    {
        if (v_ == Unknown)
            return "[Unknown]";

        std::string str{"["};
        if (v_ & Text)
        {
            str += "Text ";
        }

        if (v_ & Vision)
        {
            str += "Vision ";
        }
        if (v_ & Audio)
        {
            str += "Audio ";
        }
        str.append("]");
        return str;
    }
};

namespace std
{
    template<>
    struct hash<ModelType>
    {
        size_t operator()(ModelType const& m) const noexcept { return std::hash<int>{}(int(m)); }
    };
}

struct ModelFormat : public BaseEnum
{
    using BaseEnum::operator=;
    enum
    {
        QNN,
        MNN,
        GGUF,
        Unknown,
    };

    constexpr const char *to_string() noexcept
    {
        switch (v_)
        {
            case QNN:
                return "QNN";
            case MNN:
                return "MNN";
            case GGUF:
                return "GGUF";
            default:
                return "Unknown";
        }
    }
};

struct EmbeddingDataType : BaseEnum
{
    using BaseEnum::operator=;
    enum
    {
        None,
        INT8,
        FLOAT32,
    };

    constexpr const char *to_string() noexcept
    {
        switch (v_)
        {
            case INT8:
                return "INT8";
            case FLOAT32:
                return "FLOAT32";
            default:
                return "Unknown";
        }
    }
};

struct QNNEmbeddingType : public BaseEnum
{
    using BaseEnum::operator=;
    enum
    {
        None,
        PHI4MM,
        QWEN2_5,
        QWEN2_5_OMINI,
        QWEN3_VL,
    };

    constexpr const char *to_string() const noexcept
    {
        switch (v_)
        {
            case PHI4MM:
                return "phi4";
            case QWEN2_5:
                return "qwen2.5";
            case QWEN2_5_OMINI:
                return "qwen2.5-omini";
            case QWEN3_VL:
                return "qwen3-vl";
            default:
                return "none";
        }
    }
};

class LibAppBuilder;

struct QNNEmbedding
{
    ModelType model_types_{};
    EmbeddingDataType data_type{};
    QNNEmbeddingType embedding_type_{};
    std::vector<uint8_t> embedded_raw_buf_;
    struct InferResource
    {
        LibAppBuilder *app_builder_;
        std::string tag_;
        std::vector<std::vector<uint8_t>> bin_stacks_;
        std::vector<std::vector<uint8_t>> tails_bin_stacks_;
    };

    std::unordered_map<ModelType, InferResource> infer_resources_;

    static LibAppBuilder *LibAppbuilderCreator(const std::string &serialized_file, const std::string &tag);

    void Clean();
};

#endif
