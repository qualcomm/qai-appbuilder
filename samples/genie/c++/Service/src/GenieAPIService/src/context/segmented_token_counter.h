//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef SEGMENTED_TOKEN_COUNTER_H
#define SEGMENTED_TOKEN_COUNTER_H

#include <string>

template <class Context>
class SegmentedTokenCounter
{
public:
    explicit SegmentedTokenCounter(Context &context) : context_(context) {}

    void Append(const std::string &piece)
    {
        if (piece.empty())
        {
            return;
        }
        if (!segment_.empty() && context_.CanSplitTokenLength(segment_, piece))
        {
            total_ += context_.TokenLength(segment_);
            segment_.clear();
        }
        segment_ += piece;
    }

    void AppendNewline() { segment_ += '\n'; }

    size_t Finish()
    {
        if (!segment_.empty())
        {
            total_ += context_.TokenLength(segment_);
            segment_.clear();
        }
        return total_;
    }

private:
    Context &context_;
    std::string segment_;
    size_t total_ = 0;
};

#endif
