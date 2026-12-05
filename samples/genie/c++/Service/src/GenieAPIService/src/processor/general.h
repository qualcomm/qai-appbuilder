//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef GENERAL_H
#define GENERAL_H

#include "inkling_stream.h"
#include "processor.h"
#include <string>

class GeneralProcessor : public ModelProcessor
{
public:
    GeneralProcessor();

    std::tuple<bool, std::string>
    preprocessStream(std::string &chunkText, bool isToolResponse, std::string &toolResponse) override;

    void Clean() final;

    void SetInklingMode(bool enabled) { inkling_mode_ = enabled; }

    void NormalizeStream(std::string &message) override;

    std::string FlushStream() override;

private:
    struct Utils;

    enum class MatchState {
        NORMAL,
        MATCHING_START,
        IN_TOOL_CALL,
        MATCHING_END,
        TOOL_CALL_DONE
    };

    MatchState match_state_;
    std::string match_buffer_;
    size_t match_pos_;
    bool inkling_mode_{false};
    InklingStreamNormalizer inkling_stream_;

    void resetMatchState();
    std::tuple<bool, std::string> processNormalState(const std::string &chunkText, std::string &toolResponse);
    std::tuple<bool, std::string> processMatchingState(const std::string &chunkText, std::string &toolResponse);
};

#endif
