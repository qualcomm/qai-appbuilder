//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace llama_mem
{

struct ProcessCounters
{
    bool ok{false};
    bool has_ws_private{false};
    uint64_t private_bytes{0};
    uint64_t working_set{0};
    uint64_t ws_private{0};
    uint64_t page_faults{0};
};

struct DeviceBuffers
{
    uint64_t htp{0};
    uint64_t opencl{0};
    uint64_t other{0};

    uint64_t total() const
    {
        return htp + opencl + other;
    }
};

ProcessCounters ReadProcessCounters();

void ObserveLogLine(const char *text);

DeviceBuffers DeviceTotals();

std::string DescribeDeviceBuffers();

std::string FormatReport(const char *event, const std::string &extra = std::string());

struct BufferRecord;

class InstanceBuffers
{
public:
    InstanceBuffers() = default;

    InstanceBuffers(const InstanceBuffers &) = delete;

    InstanceBuffers &operator=(const InstanceBuffers &) = delete;

    ~InstanceBuffers();

    void Begin();

private:
    std::shared_ptr<BufferRecord> record_;
};

struct WorkingSetLimitResult
{
    bool applied{false};
    uint64_t min_bytes{0};
    uint64_t max_bytes{0};
    uint64_t effective_min_bytes{0};
    uint64_t effective_max_bytes{0};
    bool hard_max_enabled{false};
    unsigned long error{0};
    std::vector<std::string> warnings;
};

WorkingSetLimitResult ApplyWorkingSetLimit(double limit_gib);

bool LocateGgufTensor(const std::string &gguf_path, const char *tensor_name, uint64_t &file_offset,
                      uint64_t &size_bytes);

class EmbdTrimmer
{
public:
    struct Result
    {
        bool ok{false};
        uint64_t bytes{0};
        double ms{0.0};
        unsigned long error{0};
    };

    bool Init(uint64_t file_size, uint64_t tensor_offset, uint64_t tensor_size, std::string &note);

    bool ready() const
    {
        return end_ > begin_;
    }

    Result Trim() const;

    uint64_t range_bytes() const
    {
        return end_ - begin_;
    }

private:
    uintptr_t begin_{0};
    uintptr_t end_{0};
};

}
