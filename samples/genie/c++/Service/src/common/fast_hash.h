//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef FAST_HASH_H
#define FAST_HASH_H

#ifndef XXH_INLINE_ALL
#define XXH_INLINE_ALL
#endif
#include "xxhash/xxhash.h"
#include "ankerl/unordered_dense.h"

#include <cstdint>
#include <string_view>

inline uint64_t Xxh3(std::string_view text) noexcept
{
    return XXH3_64bits(text.data(), text.size());
}

struct Xxh3StringHash
{
    using is_avalanching = void;

    uint64_t operator()(std::string_view text) const noexcept { return Xxh3(text); }
};

#endif
