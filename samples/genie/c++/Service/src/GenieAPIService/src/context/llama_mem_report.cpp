//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "llama_mem_report.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <sstream>

#ifdef USE_GGUF
#include "gguf.h"
#endif

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#ifndef QUOTA_LIMITS_HARDWS_MIN_DISABLE
#define QUOTA_LIMITS_HARDWS_MIN_DISABLE 0x00000002
#endif
#ifndef QUOTA_LIMITS_HARDWS_MAX_ENABLE
#define QUOTA_LIMITS_HARDWS_MAX_ENABLE 0x00000004
#endif
#endif

namespace llama_mem
{

namespace
{

constexpr uint64_t kMiB = 1024ULL * 1024ULL;
constexpr uint64_t kGiB = 1024ULL * kMiB;

enum class DeviceClass
{
    kNone,
    kHtp,
    kOpenCl,
    kOther
};

struct Bucket
{
    uint64_t model{0};
    uint64_t kv{0};
    uint64_t rs{0};
    uint64_t compute{0};
    uint64_t misc{0};

    uint64_t total() const
    {
        return model + kv + rs + compute + misc;
    }
};

std::mutex g_mutex;
std::vector<std::shared_ptr<BufferRecord>> g_records;
BufferRecord *g_active = nullptr;

DeviceClass ClassifyBufferName(const std::string &name)
{
    if (name.empty() || name.rfind("CPU", 0) == 0)
    {
        return DeviceClass::kNone;
    }
    if (name.rfind("HTP", 0) == 0)
    {
        return DeviceClass::kHtp;
    }
    if (name.rfind("OpenCL", 0) == 0 || name.rfind("GPUOpenCL", 0) == 0)
    {
        return DeviceClass::kOpenCl;
    }
    if (name.rfind("GPU", 0) == 0 || name.rfind("Vulkan", 0) == 0 || name.rfind("CUDA", 0) == 0 ||
        name.rfind("Metal", 0) == 0)
    {
        return DeviceClass::kOther;
    }
    return DeviceClass::kNone;
}

bool PreviousWord(const char *text, const char *&position, std::string &word)
{
    while (position > text && (position[-1] == ' ' || position[-1] == '\t'))
    {
        --position;
    }
    const char *stop = position;
    while (position > text && position[-1] != ' ' && position[-1] != '\t' && position[-1] != ':')
    {
        --position;
    }
    if (stop == position)
    {
        return false;
    }
    word.assign(position, stop);
    return true;
}

bool ParseBufferSizeLine(const char *text, std::string &name, std::string &kind, uint64_t &bytes)
{
    static const char kMarker[] = " buffer size =";
    const char *marker = std::strstr(text, kMarker);
    if (!marker)
    {
        return false;
    }
    const char *cursor = marker + sizeof(kMarker) - 1;
    while (*cursor == ' ' || *cursor == '\t')
    {
        ++cursor;
    }
    char *end = nullptr;
    const double value = std::strtod(cursor, &end);
    if (end == cursor || value < 0.0)
    {
        return false;
    }
    cursor = end;
    while (*cursor == ' ')
    {
        ++cursor;
    }
    double scale = 0.0;
    if (std::strncmp(cursor, "GiB", 3) == 0)
    {
        scale = static_cast<double>(kGiB);
    }
    else if (std::strncmp(cursor, "MiB", 3) == 0)
    {
        scale = static_cast<double>(kMiB);
    }
    else if (std::strncmp(cursor, "KiB", 3) == 0)
    {
        scale = 1024.0;
    }
    else if (*cursor == 'B')
    {
        scale = 1.0;
    }
    else
    {
        return false;
    }
    bytes = static_cast<uint64_t>(value * scale + 0.5);

    const char *position = marker;
    if (!PreviousWord(text, position, kind))
    {
        return false;
    }
    return PreviousWord(text, position, name);
}

void AddToBucket(Bucket &bucket, const std::string &kind, uint64_t bytes)
{
    if (kind == "model")
    {
        bucket.model += bytes;
    }
    else if (kind == "KV")
    {
        bucket.kv += bytes;
    }
    else if (kind == "RS")
    {
        bucket.rs += bytes;
    }
    else if (kind == "compute")
    {
        bucket.compute = std::max(bucket.compute, bytes);
    }
    else
    {
        bucket.misc += bytes;
    }
}

std::string Mib(uint64_t bytes)
{
    char buffer[48];
    std::snprintf(buffer, sizeof(buffer), "%.1fMiB", static_cast<double>(bytes) / static_cast<double>(kMiB));
    return buffer;
}

std::string MibValue(uint64_t bytes)
{
    char buffer[32];
    std::snprintf(buffer, sizeof(buffer), "%.1f", static_cast<double>(bytes) / static_cast<double>(kMiB));
    return buffer;
}

uint64_t RoundUp(uint64_t value, uint64_t unit)
{
    return unit == 0 ? value : (value + unit - 1) / unit * unit;
}

#if defined(_WIN32)

struct ProcessMemoryCountersEx2
{
    DWORD cb;
    DWORD PageFaultCount;
    SIZE_T PeakWorkingSetSize;
    SIZE_T WorkingSetSize;
    SIZE_T QuotaPeakPagedPoolUsage;
    SIZE_T QuotaPagedPoolUsage;
    SIZE_T QuotaPeakNonPagedPoolUsage;
    SIZE_T QuotaNonPagedPoolUsage;
    SIZE_T PagefileUsage;
    SIZE_T PeakPagefileUsage;
    SIZE_T PrivateUsage;
    SIZE_T PrivateWorkingSetSize;
    ULONG64 SharedCommitUsage;
};

using GetProcessMemoryInfoFn = BOOL(WINAPI *)(HANDLE, void *, DWORD);

GetProcessMemoryInfoFn ResolveGetProcessMemoryInfo()
{
    static GetProcessMemoryInfoFn fn = []() -> GetProcessMemoryInfoFn
    {
        HMODULE kernel = GetModuleHandleW(L"kernel32.dll");
        if (!kernel)
        {
            return nullptr;
        }
        return reinterpret_cast<GetProcessMemoryInfoFn>(
            reinterpret_cast<void *>(GetProcAddress(kernel, "K32GetProcessMemoryInfo")));
    }();
    return fn;
}

uint64_t PageSize()
{
    SYSTEM_INFO info{};
    GetSystemInfo(&info);
    return info.dwPageSize ? info.dwPageSize : 4096;
}

void EnableIncreaseWorkingSetPrivilege()
{
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, &token))
    {
        return;
    }
    TOKEN_PRIVILEGES privileges{};
    privileges.PrivilegeCount = 1;
    privileges.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED;
    if (LookupPrivilegeValueW(nullptr, L"SeIncreaseWorkingSetPrivilege", &privileges.Privileges[0].Luid))
    {
        AdjustTokenPrivileges(token, FALSE, &privileges, sizeof(privileges), nullptr, nullptr);
    }
    CloseHandle(token);
}

#endif

}

struct BufferRecord
{
    std::map<std::string, Bucket> buckets;
};

ProcessCounters ReadProcessCounters()
{
    ProcessCounters counters;
#if defined(_WIN32)
    GetProcessMemoryInfoFn fn = ResolveGetProcessMemoryInfo();
    if (!fn)
    {
        return counters;
    }
    static std::atomic<bool> ex2_unsupported{false};
    ProcessMemoryCountersEx2 data{};
    if (!ex2_unsupported.load())
    {
        data.cb = sizeof(data);
        if (fn(GetCurrentProcess(), &data, sizeof(data)))
        {
            counters.ok = true;
            counters.has_ws_private = true;
            counters.private_bytes = data.PrivateUsage;
            counters.working_set = data.WorkingSetSize;
            counters.ws_private = data.PrivateWorkingSetSize;
            counters.page_faults = data.PageFaultCount;
            return counters;
        }
        ex2_unsupported = true;
    }
    data = ProcessMemoryCountersEx2{};
    const DWORD base_size = static_cast<DWORD>(offsetof(ProcessMemoryCountersEx2, PrivateWorkingSetSize));
    data.cb = base_size;
    if (fn(GetCurrentProcess(), &data, base_size))
    {
        counters.ok = true;
        counters.private_bytes = data.PrivateUsage;
        counters.working_set = data.WorkingSetSize;
        counters.page_faults = data.PageFaultCount;
    }
#endif
    return counters;
}

void ObserveLogLine(const char *text)
{
    if (!text || !std::strstr(text, "buffer size"))
    {
        return;
    }
    std::string name;
    std::string kind;
    uint64_t bytes = 0;
    if (!ParseBufferSizeLine(text, name, kind, bytes) || ClassifyBufferName(name) == DeviceClass::kNone)
    {
        return;
    }
    std::lock_guard<std::mutex> lock(g_mutex);
    if (!g_active)
    {
        return;
    }
    AddToBucket(g_active->buckets[name], kind, bytes);
}

DeviceBuffers DeviceTotals()
{
    DeviceBuffers totals;
    std::lock_guard<std::mutex> lock(g_mutex);
    for (const auto &record: g_records)
    {
        for (const auto &entry: record->buckets)
        {
            const uint64_t bytes = entry.second.total();
            switch (ClassifyBufferName(entry.first))
            {
                case DeviceClass::kHtp:
                    totals.htp += bytes;
                    break;
                case DeviceClass::kOpenCl:
                    totals.opencl += bytes;
                    break;
                case DeviceClass::kOther:
                    totals.other += bytes;
                    break;
                default:
                    break;
            }
        }
    }
    return totals;
}

std::string DescribeDeviceBuffers()
{
    std::map<std::string, Bucket> merged;
    {
        std::lock_guard<std::mutex> lock(g_mutex);
        for (const auto &record: g_records)
        {
            for (const auto &entry: record->buckets)
            {
                Bucket &target = merged[entry.first];
                target.model += entry.second.model;
                target.kv += entry.second.kv;
                target.rs += entry.second.rs;
                target.compute += entry.second.compute;
                target.misc += entry.second.misc;
            }
        }
    }
    std::ostringstream oss;
    bool first = true;
    for (const auto &entry: merged)
    {
        oss << (first ? "" : " ") << entry.first << "[model=" << MibValue(entry.second.model)
            << " kv=" << MibValue(entry.second.kv) << " rs=" << MibValue(entry.second.rs)
            << " compute=" << MibValue(entry.second.compute) << " misc=" << MibValue(entry.second.misc) << "]";
        first = false;
    }
    return first ? std::string("none") : oss.str();
}

std::string FormatReport(const char *event, const std::string &extra)
{
    static std::atomic<uint64_t> last_faults{0};
    static std::atomic<bool> ws_private_noted{false};

    const ProcessCounters counters = ReadProcessCounters();
    const DeviceBuffers devices = DeviceTotals();

    std::ostringstream oss;
    oss << "[Mem] event=" << event;
    if (!counters.ok)
    {
        oss << " counters=unavailable pinned_dev=" << Mib(devices.total());
    }
    else
    {
        const uint64_t previous_faults = last_faults.exchange(counters.page_faults);
        oss << " private=" << Mib(counters.private_bytes) << " ws=" << Mib(counters.working_set);
        if (counters.has_ws_private)
        {
            const uint64_t mapped = counters.working_set > counters.ws_private
                                        ? counters.working_set - counters.ws_private
                                        : 0;
            oss << " ws_private=" << Mib(counters.ws_private) << " mapped=" << Mib(mapped);
        }
        else
        {
            oss << " ws_private=n/a mapped=n/a";
            if (!ws_private_noted.exchange(true))
            {
                oss << " ws_private_note=PrivateWorkingSetSize_unsupported_on_this_windows";
            }
        }
        const uint64_t runtime_total = counters.private_bytes + devices.total();
        char gib[32];
        std::snprintf(gib, sizeof(gib), "%.2f", static_cast<double>(runtime_total) / static_cast<double>(kGiB));
        oss << " pinned_dev=" << Mib(devices.total()) << "(htp=" << Mib(devices.htp)
            << " ocl=" << Mib(devices.opencl) << " other=" << Mib(devices.other) << ")"
            << " runtime_total=" << Mib(runtime_total) << "(" << gib << "GiB)"
            << " faults=" << counters.page_faults
            << " d_faults=" << (counters.page_faults >= previous_faults ? counters.page_faults - previous_faults : 0);
    }
    if (!extra.empty())
    {
        oss << " " << extra;
    }
    return oss.str();
}

InstanceBuffers::~InstanceBuffers()
{
    if (!record_)
    {
        return;
    }
    std::lock_guard<std::mutex> lock(g_mutex);
    g_records.erase(std::remove(g_records.begin(), g_records.end(), record_), g_records.end());
    if (g_active == record_.get())
    {
        g_active = g_records.empty() ? nullptr : g_records.back().get();
    }
}

void InstanceBuffers::Begin()
{
    std::lock_guard<std::mutex> lock(g_mutex);
    record_ = std::make_shared<BufferRecord>();
    g_records.push_back(record_);
    g_active = record_.get();
}

WorkingSetLimitResult ApplyWorkingSetLimit(double limit_gib)
{
    WorkingSetLimitResult result;
#if defined(_WIN32)
    if (!(limit_gib > 0.0))
    {
        result.warnings.push_back("memory_limit_gib must be a positive number, ignored");
        return result;
    }
    const uint64_t page = PageSize();
    uint64_t max_bytes = static_cast<uint64_t>(limit_gib * static_cast<double>(kGiB));
    max_bytes -= max_bytes % page;
    const ProcessCounters counters = ReadProcessCounters();
    uint64_t min_bytes = RoundUp(counters.ok ? counters.private_bytes : 0, 64 * kMiB) + 256 * kMiB;
    if (min_bytes > max_bytes / 2)
    {
        min_bytes = (max_bytes / 2) - ((max_bytes / 2) % page);
        result.warnings.push_back(
            "private bytes plus headroom exceed half of the limit; private pages are not protected from being "
            "trimmed to the page file once the hard maximum is reached");
    }
    if (counters.ok && counters.private_bytes >= max_bytes)
    {
        result.warnings.push_back("limit is not above private bytes; the process will page its own private memory");
    }
    result.min_bytes = min_bytes;
    result.max_bytes = max_bytes;

    EnableIncreaseWorkingSetPrivilege();
    const DWORD flags = QUOTA_LIMITS_HARDWS_MAX_ENABLE | QUOTA_LIMITS_HARDWS_MIN_DISABLE;
    SetLastError(0);
    BOOL ok = SetProcessWorkingSetSizeEx(GetCurrentProcess(), static_cast<SIZE_T>(min_bytes),
                                         static_cast<SIZE_T>(max_bytes), flags);
    if (!ok)
    {
        result.error = GetLastError();
        result.warnings.push_back("SetProcessWorkingSetSizeEx failed with error " + std::to_string(result.error) +
                                  (result.error == ERROR_PRIVILEGE_NOT_HELD ? " (ERROR_PRIVILEGE_NOT_HELD)" : "") +
                                  ", retrying with the default minimum");
        result.min_bytes = 204800;
        SetLastError(0);
        ok = SetProcessWorkingSetSizeEx(GetCurrentProcess(), static_cast<SIZE_T>(result.min_bytes),
                                        static_cast<SIZE_T>(max_bytes), flags);
        if (!ok)
        {
            result.error = GetLastError();
            result.warnings.push_back("retry failed with error " + std::to_string(result.error) +
                                      ", working set limit not applied");
            return result;
        }
    }
    result.applied = true;
    SIZE_T current_min = 0;
    SIZE_T current_max = 0;
    DWORD current_flags = 0;
    if (GetProcessWorkingSetSizeEx(GetCurrentProcess(), &current_min, &current_max, &current_flags))
    {
        result.effective_min_bytes = current_min;
        result.effective_max_bytes = current_max;
        result.hard_max_enabled = (current_flags & QUOTA_LIMITS_HARDWS_MAX_ENABLE) != 0;
    }
#else
    (void) limit_gib;
    result.warnings.push_back("working set limit is only supported on Windows");
#endif
    return result;
}

bool LocateGgufTensor(const std::string &gguf_path, const char *tensor_name, uint64_t &file_offset,
                      uint64_t &size_bytes)
{
#ifdef USE_GGUF
    gguf_init_params params{};
    params.no_alloc = true;
    params.ctx = nullptr;
    gguf_context *context = gguf_init_from_file(gguf_path.c_str(), params);
    if (!context)
    {
        return false;
    }
    bool found = false;
    const int64_t index = gguf_find_tensor(context, tensor_name);
    if (index >= 0)
    {
        file_offset = static_cast<uint64_t>(gguf_get_data_offset(context)) +
                      static_cast<uint64_t>(gguf_get_tensor_offset(context, index));
        size_bytes = static_cast<uint64_t>(gguf_get_tensor_size(context, index));
        found = true;
    }
    gguf_free(context);
    return found;
#else
    (void) gguf_path;
    (void) tensor_name;
    (void) file_offset;
    (void) size_bytes;
    return false;
#endif
}

bool EmbdTrimmer::Init(uint64_t file_size, uint64_t tensor_offset, uint64_t tensor_size, std::string &note)
{
    begin_ = 0;
    end_ = 0;
#if defined(_WIN32)
    SYSTEM_INFO info{};
    GetSystemInfo(&info);
    const uint64_t page = info.dwPageSize ? info.dwPageSize : 4096;
    const uint64_t view_size = RoundUp(file_size, page);

    std::map<const void *, uint64_t> mapped_sizes;
    uintptr_t address = reinterpret_cast<uintptr_t>(info.lpMinimumApplicationAddress);
    const uintptr_t limit = reinterpret_cast<uintptr_t>(info.lpMaximumApplicationAddress);
    MEMORY_BASIC_INFORMATION mbi{};
    while (address < limit && VirtualQuery(reinterpret_cast<LPCVOID>(address), &mbi, sizeof(mbi)) == sizeof(mbi))
    {
        if (mbi.Type == MEM_MAPPED && mbi.State == MEM_COMMIT)
        {
            mapped_sizes[mbi.AllocationBase] += mbi.RegionSize;
        }
        const uintptr_t next = reinterpret_cast<uintptr_t>(mbi.BaseAddress) + mbi.RegionSize;
        if (next <= address)
        {
            break;
        }
        address = next;
    }

    const void *base = nullptr;
    size_t candidates = 0;
    for (const auto &entry: mapped_sizes)
    {
        if (entry.second >= view_size && entry.second <= view_size + kMiB)
        {
            if (!base)
            {
                base = entry.first;
            }
            ++candidates;
        }
    }
    if (!base)
    {
        note = "no committed mapped view of " + std::to_string(view_size) + " bytes found (model not mmap-loaded?)";
        return false;
    }
    if (candidates > 1)
    {
        note = std::to_string(candidates) + " mapped views match the file size, using the lowest address";
    }
    if (tensor_offset + tensor_size > view_size || tensor_size == 0)
    {
        note = "tensor range lies outside the mapped view";
        return false;
    }
    const uintptr_t range_begin = reinterpret_cast<uintptr_t>(base) + static_cast<uintptr_t>(tensor_offset);
    const uintptr_t range_end = range_begin + static_cast<uintptr_t>(tensor_size);
    begin_ = (range_begin + page - 1) / page * page;
    end_ = range_end / page * page;
    if (end_ <= begin_)
    {
        begin_ = 0;
        end_ = 0;
        note = "tensor range smaller than one page";
        return false;
    }
    return true;
#else
    (void) file_size;
    (void) tensor_offset;
    (void) tensor_size;
    note = "embedding page trimming is only supported on Windows";
    return false;
#endif
}

EmbdTrimmer::Result EmbdTrimmer::Trim() const
{
    Result result;
#if defined(_WIN32)
    if (!ready())
    {
        return result;
    }
    const auto start = std::chrono::steady_clock::now();
    SetLastError(0);
    const BOOL ok = VirtualUnlock(reinterpret_cast<LPVOID>(begin_), static_cast<SIZE_T>(end_ - begin_));
    const DWORD error = GetLastError();
    result.ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
    result.error = error;
    result.ok = ok || error == ERROR_NOT_LOCKED;
    result.bytes = end_ - begin_;
#endif
    return result;
}

}
