//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef THINK_TAG_LATCH_H
#define THINK_TAG_LATCH_H

#include <cstddef>
#include <cstring>
#include <string>

namespace think_tag_latch
{

// Same answer as text.find(tag) != npos on an append-only buffer, but each call only scans the
// bytes added since the previous one instead of the whole reply.
struct Latch
{
    explicit Latch(const char *t) : tag(t), len(std::strlen(t)) {}

    bool Seen(const std::string &text)
    {
        if (!found)
        {
            const size_t from = scanned >= len ? scanned - (len - 1) : 0;
            found = text.find(tag, from) != std::string::npos;
            scanned = text.size();
        }
        return found;
    }

    const char *tag;
    size_t len;
    size_t scanned = 0;
    bool found = false;
};

}  // namespace think_tag_latch

#endif  // THINK_TAG_LATCH_H
