//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "llama_cpp.h"
#include <llama.h>
#include <arg.h>
#include <common.h>
#include <ggml-backend.h>
#include <sampling.h>
#include <speculative.h>
#include "log.h"
#include "utils.h"
#include "llama_speculative_config.h"
#include "llama_placement.h"
#include "llama_moe_placement.h"
#include "llama_mem_report.h"
#include "degenerate_repeat_guard.h"
#include "think_budget_floor.h"
#include "think_tag_latch.h"
#include "token_split_boundary.h"
#include "watermark_provider_host.h"
#include "llama_watermark_sampler.h"
#include <filesystem>
#include <fstream>
#include <sstream>
#include <iomanip>
#include <algorithm>
#include <cctype>
#include <thread>
#include <chrono>
#include <atomic>
#include <cstddef>
#include <cstdlib>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

namespace fs = std::filesystem;

static std::atomic<bool> g_llama_prefix_cache_enabled{true};
static std::atomic<int> g_llama_prefix_head_checkpoints{2};
static std::atomic<bool> g_llama_prefix_head_checkpoints_explicit{false};
static std::atomic<bool> g_degenerate_repeat_guard_enabled{true};
static std::atomic<int> g_degenerate_repeat_guard_max_period{128};
static std::atomic<int> g_degenerate_repeat_guard_min_span_bytes{256};
static std::mutex g_llama_backend_mutex;
static std::atomic<int> g_llama_backend_refs{0};
static std::atomic<bool> g_ggml_backends_loaded{false};

#if defined(_WIN32)
static std::atomic<bool> g_disable_omp_spin{false};

static void DisableOpenMpSpinWait()
{
    thread_local bool done = false;
    if (done)
    {
        return;
    }
    done = true;
    for (const wchar_t *name : {L"libomp140.aarch64.dll", L"libomp140.x86_64.dll", L"libiomp5md.dll"})
    {
        if (HMODULE omp = GetModuleHandleW(name))
        {
            if (auto fn = reinterpret_cast<void (*)(int)>(GetProcAddress(omp, "kmp_set_blocktime")))
            {
                fn(0);
                My_Log{} << "[Env] OpenMP blocktime set to 0 on the query thread\n";
            }
            return;
        }
    }
}

static std::wstring ModuleDirectory(HMODULE module)
{
    std::wstring buffer(MAX_PATH * 2, L'\0');
    const DWORD length = GetModuleFileNameW(module, buffer.data(), static_cast<DWORD>(buffer.size()));
    if (length == 0 || length >= buffer.size())
    {
        return {};
    }
    buffer.resize(length);
    return fs::path(buffer).parent_path().wstring();
}

static std::string WideToUtf8(const std::wstring &wide)
{
    if (wide.empty())
    {
        return {};
    }
    const int size = WideCharToMultiByte(CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()),
                                         nullptr, 0, nullptr, nullptr);
    if (size <= 0)
    {
        return {};
    }
    std::string utf8(static_cast<size_t>(size), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()),
                        utf8.data(), size, nullptr, nullptr);
    return utf8;
}

static std::wstring TrimTrailingSeparators(std::wstring path)
{
    while (!path.empty() && (path.back() == L'\\' || path.back() == L'/'))
    {
        path.pop_back();
    }
    return path;
}

static bool PathListContains(const std::wstring &list, const std::wstring &dir)
{
    const std::wstring target = TrimTrailingSeparators(dir);
    size_t start = 0;
    while (start <= list.size())
    {
        size_t end = list.find(L';', start);
        if (end == std::wstring::npos)
        {
            end = list.size();
        }
        const std::wstring segment = TrimTrailingSeparators(list.substr(start, end - start));
        if (!segment.empty() &&
            CompareStringOrdinal(segment.c_str(), -1, target.c_str(), -1, TRUE) == CSTR_EQUAL)
        {
            return true;
        }
        start = end + 1;
    }
    return false;
}
#endif

static void LogHexagonError(const char *what) noexcept
{
    try
    {
        My_Log{My_Log::Level::kWarning} << "[Hexagon] environment/device probe failed: " << what << std::endl;
    }
    catch (...)
    {
    }
}

static bool PrepareHexagonEnvironment()
{
    static std::once_flag once;
    static bool dll_found = false;
#if defined(_WIN32)
    std::call_once(once, []()
    {
        try
        {
            std::vector<std::wstring> candidates;
            if (HMODULE loaded = GetModuleHandleW(L"ggml-hexagon.dll"))
            {
                candidates.push_back(ModuleDirectory(loaded));
            }
            candidates.push_back(ModuleDirectory(nullptr));
            {
                std::error_code cwd_ec;
                const fs::path cwd = fs::current_path(cwd_ec);
                if (!cwd_ec)
                {
                    candidates.push_back(cwd.wstring());
                }
            }

            std::wstring dir;
            for (const auto &candidate: candidates)
            {
                std::error_code ec;
                if (!candidate.empty() && fs::exists(fs::path(candidate) / L"ggml-hexagon.dll", ec))
                {
                    dir = candidate;
                    break;
                }
            }
            if (!dir.empty())
            {
                dll_found = true;

                std::wstring current;
                const DWORD needed = GetEnvironmentVariableW(L"ADSP_LIBRARY_PATH", nullptr, 0);
                if (needed > 1)
                {
                    current.resize(needed);
                    const DWORD copied = GetEnvironmentVariableW(L"ADSP_LIBRARY_PATH", current.data(), needed);
                    current.resize(copied);
                }
                if (PathListContains(current, dir))
                {
                    My_Log{} << "[Hexagon] ADSP_LIBRARY_PATH already contains " << WideToUtf8(dir) << "\n";
                }
                else
                {
                    std::wstring value = current;
                    if (!value.empty() && value.back() != L';')
                    {
                        value += L';';
                    }
                    value += dir;
                    _wputenv_s(L"ADSP_LIBRARY_PATH", value.c_str());
                    My_Log{} << "[Hexagon] ADSP_LIBRARY_PATH=" << WideToUtf8(value) << "\n";
                }
            }
        }
        catch (const std::exception &e)
        {
            LogHexagonError(e.what());
        }
        catch (...)
        {
            LogHexagonError("unknown error");
        }
    });
#else
    (void) once;
#endif
    return dll_found;
}

void EnsureGgmlBackendsLoaded()
{
    static std::once_flag once;
    std::call_once(once, []()
    {
        PrepareHexagonEnvironment();
        ggml_backend_load_all();
        g_ggml_backends_loaded.store(true);
    });
}

static void SetDefaultEnv(const char *name, const char *value, const char *reason = nullptr)
{
    if (std::getenv(name) != nullptr)
    {
        return;
    }
#if defined(_WIN32)
    _putenv_s(name, value);
#else
    setenv(name, value, 1);
#endif
    My_Log{} << "[Env] " << name << "=" << value << " set"
             << (reason ? std::string(" (") + reason + ")" : std::string()) << "\n";
}

static bool ExtraArgsSelectHtp(const std::vector<std::string> &extra_args)
{
    return std::any_of(extra_args.begin(), extra_args.end(), [](const std::string &arg)
    {
        return arg.rfind("HTP", 0) == 0 || arg.find(",HTP") != std::string::npos;
    });
}

static bool ExtraArgsHasFlag(const std::vector<std::string> &extra_args, const char *short_flag, const char *long_flag)
{
    return std::any_of(extra_args.begin(), extra_args.end(), [&](const std::string &arg)
    {
        const std::string flag = arg.substr(0, arg.find('='));
        return flag == short_flag || flag == long_flag;
    });
}

static bool ExtraArgsUseQ8Kv(const std::vector<std::string> &extra_args)
{
    const auto last_is_q8 = [&extra_args](const char *short_flag, const char *long_flag)
    {
        bool is_q8 = false;
        for (size_t i = 0; i < extra_args.size(); ++i)
        {
            const size_t eq = extra_args[i].find('=');
            const std::string flag = extra_args[i].substr(0, eq);
            if (flag != short_flag && flag != long_flag)
            {
                continue;
            }
            if (eq != std::string::npos)
            {
                is_q8 = extra_args[i].compare(eq + 1, std::string::npos, "q8_0") == 0;
            }
            else
            {
                is_q8 = i + 1 < extra_args.size() && extra_args[i + 1] == "q8_0";
            }
        }
        return is_q8;
    };
    return last_is_q8("-ctk", "--cache-type-k") && last_is_q8("-ctv", "--cache-type-v");
}

static void ApplyHtpSpeculativeEnvDefaults()
{
    if (!g_ggml_backends_loaded.load())
    {
        SetDefaultEnv("GGML_HEXAGON_FA_SELECT", "2");
    }
    else if (std::getenv("GGML_HEXAGON_FA_SELECT") == nullptr)
    {
        My_Log{My_Log::Level::kWarning}
            << "[Env] GGML_HEXAGON_FA_SELECT=2 not applied: the Hexagon backend reads it once when the ggml "
               "backends are registered, and that already happened\n";
    }
#if defined(_WIN32)
    g_disable_omp_spin.store(true);
#endif
}

static void ApplyConfiguredEnv(const json &model_json)
{
    if (!model_json.contains("llama") || !model_json["llama"].is_object() ||
        !model_json["llama"].contains("env") || !model_json["llama"]["env"].is_object())
    {
        return;
    }
    for (const auto &item: model_json["llama"]["env"].items())
    {
        const std::string &name = item.key();
        if (!item.value().is_string() || (name.rfind("GGML_", 0) != 0 && name.rfind("LLAMA_", 0) != 0))
        {
            My_Log{My_Log::Level::kWarning} << "[Env] llama.env entry ignored: " << name << "\n";
            continue;
        }
        SetDefaultEnv(name.c_str(), item.value().get<std::string>().c_str());
    }
}

static std::string ReadGgufArchitecture(const std::string &gguf_path)
{
    if (gguf_path.empty())
    {
        return {};
    }
    gguf_init_params params{true, nullptr};
    gguf_context *ctx = gguf_init_from_file(gguf_path.c_str(), params);
    if (!ctx)
    {
        return {};
    }
    std::string arch;
    const int64_t key = gguf_find_key(ctx, "general.architecture");
    if (key >= 0 && gguf_get_kv_type(ctx, key) == GGUF_TYPE_STRING)
    {
        arch = gguf_get_val_str(ctx, key);
    }
    gguf_free(ctx);
    return arch;
}

static bool EnvConfiguredByModel(const json &model_json, const char *name)
{
    return model_json.contains("llama") && model_json["llama"].is_object() &&
           model_json["llama"].contains("env") && model_json["llama"]["env"].is_object() &&
           model_json["llama"]["env"].contains(name) && model_json["llama"]["env"][name].is_string();
}

static std::vector<std::string> ReadConfiguredExtraArgs(const json &model_json)
{
    std::vector<std::string> extra_args;
    if (model_json.contains("llama") && model_json["llama"].is_object() &&
        model_json["llama"].contains("extra_args") && model_json["llama"]["extra_args"].is_array())
    {
        for (const auto &arg: model_json["llama"]["extra_args"])
        {
            if (arg.is_string())
            {
                extra_args.push_back(arg.get<std::string>());
            }
        }
    }
    return extra_args;
}

static constexpr int32_t kQwen4expHtpThreads = 6;
static constexpr int32_t kQwen4expHtpThreadsBatch = 18;

static bool HtpRequested(const std::vector<std::string> &extra_args, const std::vector<std::string> &devices)
{
    return ExtraArgsSelectHtp(extra_args) || std::find(devices.begin(), devices.end(), "npu") != devices.end();
}

static bool IsQwen4expOnHtp(const std::vector<std::string> &extra_args, const std::vector<std::string> &devices,
                            const std::string &gguf_path)
{
    return HtpRequested(extra_args, devices) && ReadGgufArchitecture(gguf_path) == "qwen4exp";
}

static bool ExtraArgsHasAffinityFlag(const std::vector<std::string> &extra_args)
{
    static const char *const flags[] = {"-C", "--cpu-mask", "-Cr", "--cpu-range", "-Cb", "--cpu-mask-batch", "-Crb",
                                        "--cpu-range-batch", "--cpu-strict", "--cpu-strict-batch", "--prio",
                                        "--prio-batch", "--poll", "--poll-batch"};
    return std::any_of(std::begin(flags), std::end(flags), [&](const char *flag)
    {
        return ExtraArgsHasFlag(extra_args, flag, flag);
    });
}

#if defined(_WIN32)
static constexpr int32_t kWindowsAffinityCpus = 64;

struct DecodeCores
{
    std::vector<int32_t> cores;
    int32_t efficiency_class{};
    int32_t class_count{};
};

static const char *SelectDecodeCores(int32_t n_threads, DecodeCores &out)
{
    ULONG length = 0;
    GetSystemCpuSetInformation(nullptr, 0, &length, GetCurrentProcess(), 0);
    if (length == 0)
    {
        return "cpu set information unavailable";
    }
    std::vector<uint8_t> buffer(length);
    if (!GetSystemCpuSetInformation(reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buffer.data()), length, &length,
                                    GetCurrentProcess(), 0))
    {
        return "cpu set information unavailable";
    }
    std::vector<std::pair<int32_t, int32_t>> cpus;
    for (ULONG offset = 0; offset < length;)
    {
        const auto *info = reinterpret_cast<const SYSTEM_CPU_SET_INFORMATION *>(buffer.data() + offset);
        if (info->Size == 0)
        {
            break;
        }
        if (info->Type == CpuSetInformation && info->CpuSet.Group == 0 &&
            info->CpuSet.LogicalProcessorIndex < kWindowsAffinityCpus)
        {
            cpus.emplace_back(info->CpuSet.EfficiencyClass, info->CpuSet.LogicalProcessorIndex);
        }
        offset += info->Size;
    }
    std::sort(cpus.begin(), cpus.end());
    int32_t class_count = cpus.empty() ? 0 : 1;
    for (size_t i = 1; i < cpus.size(); ++i)
    {
        class_count += cpus[i].first != cpus[i - 1].first ? 1 : 0;
    }
    if (class_count < 2)
    {
        return "no efficiency classes to tell cores apart";
    }
    const int32_t top_class = cpus.back().first;
    std::vector<int32_t> top_cores;
    for (const auto &cpu: cpus)
    {
        if (cpu.first == top_class)
        {
            top_cores.push_back(cpu.second);
        }
    }
    if (n_threads <= 0 || top_cores.size() < static_cast<size_t>(n_threads))
    {
        return "top efficiency class has too few cores";
    }
    out.cores.assign(top_cores.end() - n_threads, top_cores.end());
    out.efficiency_class = top_class;
    out.class_count = class_count;
    return nullptr;
}

static std::string FormatCoreRanges(const std::vector<int32_t> &cores)
{
    std::string text;
    for (size_t i = 0; i < cores.size();)
    {
        size_t last = i;
        while (last + 1 < cores.size() && cores[last + 1] == cores[last] + 1)
        {
            ++last;
        }
        text += (text.empty() ? "" : ",") + std::to_string(cores[i]);
        if (last > i)
        {
            text += "-" + std::to_string(cores[last]);
        }
        i = last + 1;
    }
    return text;
}

static void ApplyDecodeAffinity(common_params &params)
{
    DecodeCores selected;
    if (const char *reason = SelectDecodeCores(params.cpuparams.n_threads, selected))
    {
        My_Log{} << "[Affinity] decode pool not pinned (qwen4exp default): " << reason << "\n";
        return;
    }
    std::fill(std::begin(params.cpuparams.cpumask), std::end(params.cpuparams.cpumask), false);
    for (const int32_t core: selected.cores)
    {
        params.cpuparams.cpumask[core] = true;
    }
    params.cpuparams.mask_valid = true;
    params.cpuparams.strict_cpu = true;
    params.cpuparams.poll = 0;
    My_Log{} << "[Affinity] decode pool pinned to cores " << FormatCoreRanges(selected.cores)
             << " (efficiency class " << selected.efficiency_class << " of " << selected.class_count
             << "), strict, poll=0 (qwen4exp default)\n";
}
#endif

static void ApplyArchEnvDefaults(const json &model_json, const std::vector<std::string> &devices,
                                 const std::vector<std::string> &extra_args, const std::string &model_dir,
                                 const std::string &draft_relative_path)
{
    if (model_dir.empty() || std::getenv("GGML_HEXAGON_NHVX") != nullptr ||
        EnvConfiguredByModel(model_json, "GGML_HEXAGON_NHVX"))
    {
        return;
    }
    if (!HtpRequested(extra_args, devices))
    {
        return;
    }
    const std::string draft_gguf_path =
            draft_relative_path.empty() ? std::string() : (fs::path(model_dir) / draft_relative_path).string();
    if (ReadGgufArchitecture(llama_speculative::FindMainGguf(model_dir, draft_gguf_path)) != "qwen4exp")
    {
        return;
    }
    if (g_ggml_backends_loaded.load())
    {
        My_Log{My_Log::Level::kWarning}
            << "[Env] GGML_HEXAGON_NHVX=7 not applied (qwen4exp default): the Hexagon backend reads it once when "
               "the ggml backends are registered, and that already happened\n";
        return;
    }
    SetDefaultEnv("GGML_HEXAGON_NHVX", "7", "qwen4exp default");
}

void LlamaCppApplyHtpSpeculativeEnvDefaults(const json &model_json, const std::vector<std::string> &devices,
                                            const std::string &model_dir)
{
    if (!model_json.is_object())
    {
        return;
    }
    ApplyConfiguredEnv(model_json);
    const std::vector<std::string> extra_args = ReadConfiguredExtraArgs(model_json);
    const llama_speculative::DraftModelConfig draft_config = llama_speculative::DraftModelConfig::ParseFrom(model_json);
    ApplyArchEnvDefaults(model_json, devices, extra_args, model_dir, draft_config.path);
    if (std::find(devices.begin(), devices.end(), "npu") != devices.end())
    {
        return;
    }
    const llama_spec::SpecMode spec_mode = draft_config.mode();
    if (!spec_mode.draft_file && !spec_mode.draft_free)
    {
        return;
    }
    if (ExtraArgsSelectHtp(extra_args))
    {
        ApplyHtpSpeculativeEnvDefaults();
    }
}

bool LlamaCppHasHtpDevice()
{
    static std::once_flag once;
    static bool has_htp = false;
    std::call_once(once, []()
    {
        try
        {
            const bool dll_found = PrepareHexagonEnvironment();
            EnsureGgmlBackendsLoaded();

            std::string registered;
            const size_t count = ggml_backend_dev_count();
            for (size_t i = 0; i < count; ++i)
            {
                const char *name = ggml_backend_dev_name(ggml_backend_dev_get(i));
                registered += std::string(registered.empty() ? "" : ", ") + (name ? name : "?");
            }

            ggml_backend_dev_t htp = ggml_backend_dev_by_name("HTP0");
            has_htp = htp != nullptr;
            if (has_htp)
            {
                const char *desc = ggml_backend_dev_description(htp);
                My_Log{} << "[Hexagon] HTP0 available (" << (desc ? desc : "") << "); ggml devices: "
                         << registered << "\n";
            }
            else if (!dll_found)
            {
                My_Log{My_Log::Level::kWarning}
                    << "[Hexagon] HTP0 unavailable: ggml-hexagon.dll not found in the host exe directory or the current directory; ggml devices: "
                    << registered << std::endl;
            }
            else
            {
                My_Log{My_Log::Level::kWarning}
                    << "[Hexagon] HTP0 unavailable: ggml-hexagon.dll was found but registered no HTP0 device "
                       "(check NPU driver, htp skel/.cat next to the dll, test signing); ggml devices: "
                    << registered << std::endl;
            }
        }
        catch (const std::exception &e)
        {
            LogHexagonError(e.what());
        }
        catch (...)
        {
            LogHexagonError("unknown error");
        }
    });
    return has_htp;
}

static inline int64_t now_ms()
{
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}

class LlamaBackendRef
{
public:
    LlamaBackendRef() = default;

    LlamaBackendRef(const LlamaBackendRef &) = delete;

    LlamaBackendRef &operator=(const LlamaBackendRef &) = delete;

    void Acquire()
    {
        std::lock_guard<std::mutex> lk(g_llama_backend_mutex);
        if (!acquired_)
        {
            if (g_llama_backend_refs.fetch_add(1) == 0)
            {
                llama_backend_init();
            }
            acquired_ = true;
        }
    }

    ~LlamaBackendRef()
    {
        if (!acquired_)
        {
            return;
        }
        std::lock_guard<std::mutex> lk(g_llama_backend_mutex);
        if (g_llama_backend_refs.fetch_sub(1) == 1)
        {
            llama_backend_free();
        }
    }

private:
    bool acquired_{false};
};

class LLAMACppBuilder::Impl
{
public:
    explicit Impl(common_params &&params, llama_flash_attn_type draft_flash_attn = LLAMA_FLASH_ATTN_TYPE_AUTO)
            : params_{std::move(params)}, draft_flash_attn_{draft_flash_attn}
    {
        mem_buffers_.Begin();

        params_.warmup = false;

        if (params_.embedding)
        {
            throw std::runtime_error("embedding is not support yet");
        }

        if (params_.n_ctx != 0 && params_.n_ctx < 8)
        {
            params_.n_ctx = 4096;
        }

        common_init();

        RegisterLogAdapter();

        backend_ref_.Acquire();
        llama_numa_init(params_.numa);

        const auto main_init_start = std::chrono::steady_clock::now();
        llama_init = common_init_from_params(params_);
        My_Log{} << "[LLAMACpp][timing] stage=main_model_init ms="
                 << std::chrono::duration_cast<std::chrono::milliseconds>(
                        std::chrono::steady_clock::now() - main_init_start).count() << "\n";
        llama_model *model = llama_init->model();
        llama_context *ctx = llama_init->context();

        if (model == nullptr)
        {
            throw TargetWeightsLoadError("unable to load model");
        }

        if (ctx == nullptr)
        {
            throw std::runtime_error("unable to create llama context for model");
        }

        vocab = llama_model_get_vocab(model);
        split_boundary_ = TokenSplitBoundary::Build(model);

        const auto harmony_start_tokens = common_tokenize(ctx, "<|start|>", false, true);
        if (harmony_start_tokens.size() == 1)
        {
            harmony_start_token_ = harmony_start_tokens[0];
        }

        smpl = llama_init->sampler(0);
        if (!smpl)
        {
            throw std::runtime_error("failed to initialize sampling subsystem");
        }

        if (WatermarkProviderHost::Instance().HasTokenHook())
        {
            const GenieWatermarkProviderVTable* vt = WatermarkProviderHost::Instance().GetVTable();
            const uint32_t n_vocab = static_cast<uint32_t>(llama_vocab_n_tokens(vocab));
            GenieWatermarkTokenHook* hook = WatermarkProviderHost::Instance().CreateTokenHook(n_vocab, /*seed=*/0);
            if (vt && hook)
            {
                llama_sampler* wm_smp = create_watermark_sampler(vt, hook, n_vocab, /*seed=*/0);
                llama_sampler* chain  = common_sampler_get(smpl);
                std::vector<llama_sampler*> saved;
                while (llama_sampler_chain_n(chain) > 0)
                {
                    saved.push_back(llama_sampler_chain_remove(chain, 0));
                }
                llama_sampler_chain_add(chain, wm_smp);
                for (llama_sampler* s : saved)
                {
                    llama_sampler_chain_add(chain, s);
                }
                My_Log{My_Log::Level::kInfo} << "[LLAMACpp] Watermark token hook inserted at front of sampling chain"
                         << " (n_vocab=" << n_vocab << ")\n";
            }
            else
            {
                My_Log{My_Log::Level::kWarning}
                    << "[LLAMACpp] Watermark token hook creation failed; running without watermark\n";
            }
        }

        auto *cpu_dev = ggml_backend_dev_by_type(GGML_BACKEND_DEVICE_TYPE_CPU);
        if (!cpu_dev)
        {
            throw std::runtime_error("no CPU backend found");
        }
        auto *reg = ggml_backend_dev_backend_reg(cpu_dev);
        ggml_threadpool_new_fn = (decltype(ggml_threadpool_new) *) ggml_backend_reg_get_proc_address(reg, "ggml_threadpool_new");
        ggml_threadpool_free_fn = (decltype(ggml_threadpool_free) *) ggml_backend_reg_get_proc_address(reg, "ggml_threadpool_free");

        struct ggml_threadpool_params tpp_batch =
                ggml_threadpool_params_from_cpu_params(params_.cpuparams_batch);
        struct ggml_threadpool_params tpp =
                ggml_threadpool_params_from_cpu_params(params_.cpuparams);

        set_process_priority(params_.cpuparams.priority);

        if (!ggml_threadpool_params_match(&tpp, &tpp_batch))
        {
            threadpool_batch = ggml_threadpool_new_fn(&tpp_batch);
            if (!threadpool_batch)
            {
                throw std::runtime_error("threadpool create failed with tpp");
            }
            tpp.paused = true;
        }

        threadpool = ggml_threadpool_new_fn(&tpp);
        if (!threadpool)
        {
            throw std::runtime_error("threadpool create failed");
        }

        llama_attach_threadpool(ctx, threadpool, threadpool_batch);

        llama_perf_context_reset(ctx);

        if (!llama_model_has_encoder(model))
        {
            GGML_ASSERT(!llama_vocab_get_add_eos(vocab));
        }

        const bool has_draft_file = !params_.speculative.draft.mparams.path.empty();
        const auto &spec_types = params_.speculative.types;
        const bool has_mtp_type =
            std::find(spec_types.begin(), spec_types.end(), COMMON_SPECULATIVE_TYPE_DRAFT_MTP) != spec_types.end();
        const bool has_spec_type = std::any_of(spec_types.begin(), spec_types.end(),
                                               [](common_speculative_type t)
                                               { return t != COMMON_SPECULATIVE_TYPE_NONE; });
        is_speculative_ = has_draft_file || has_spec_type;
        if (is_speculative_ && !has_draft_file && RecurrentRollbackMissing(model, ctx))
        {
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACpp] speculative decoding disabled: the model keeps recurrent state and no spec type "
                   "reserves rollback slots (n_rs_seq=0); rejected drafts would corrupt it. Use a spec_type that "
                   "includes draft-mtp, or remove draft_model" << std::endl;
            is_speculative_ = false;
        }
        if (is_speculative_)
        {
            const bool needs_draft_context = has_draft_file || has_mtp_type;
            if (needs_draft_context)
            {
                common_params params_dft = common_base_params_to_speculative(params_);

                params_dft.flash_attn_type = draft_flash_attn_;
                My_Log{} << "[LLAMACpp] draft flash_attn: "
                         << llama_flash_attn_type_name(params_dft.flash_attn_type)
                         << " (target: " << llama_flash_attn_type_name(params_.flash_attn_type) << ")\n";
                const auto draft_init_start = std::chrono::steady_clock::now();
                draft_init_ = common_speculative_init_from_params(params_dft, model, ctx);
                My_Log{} << "[LLAMACpp][timing] stage=draft_model_init ms="
                         << std::chrono::duration_cast<std::chrono::milliseconds>(
                                std::chrono::steady_clock::now() - draft_init_start).count() << "\n";
                if (!draft_init_ || !draft_init_->context() || (has_draft_file && !draft_init_->model()))
                {
                    throw std::runtime_error("unable to load draft model for speculative decoding");
                }
                params_.speculative.draft.ctx_dft = draft_init_->context();
            }
            params_.speculative.draft.ctx_tgt = ctx;

            const auto speculative_state_start = std::chrono::steady_clock::now();
            spec_.reset(common_speculative_init(params_.speculative, /*n_seq=*/1));
            My_Log{} << "[LLAMACpp][timing] stage=speculative_state_init ms="
                     << std::chrono::duration_cast<std::chrono::milliseconds>(
                            std::chrono::steady_clock::now() - speculative_state_start).count() << "\n";
            if (!spec_)
            {
                throw std::runtime_error("failed to initialize speculative decoding state");
            }

            if (has_draft_file)
            {
                My_Log{} << "[LLAMACpp] Speculative decoding ENABLED: draft_model="
                         << params_.speculative.draft.mparams.path
                         << ", n_max=" << params_.speculative.draft.n_max
                         << ", p_min=" << params_.speculative.draft.p_min
                         << ", n_gpu_layers=" << params_.speculative.draft.n_gpu_layers << "\n";
            }
            else
            {
                My_Log{} << "[LLAMACpp] Speculative decoding ENABLED without a draft file: mtp="
                         << (has_mtp_type ? 1 : 0)
                         << ", n_max=" << params_.speculative.draft.n_max
                         << ", p_min=" << params_.speculative.draft.p_min
                         << ", n_rs_seq=" << llama_n_rs_seq(ctx) << "\n";
            }

            const auto reserve_start = std::chrono::steady_clock::now();
            ReserveWorstCaseGraph(ctx);
            My_Log{} << "[LLAMACpp][timing] stage=reserve_worst_case_graph ms="
                     << std::chrono::duration_cast<std::chrono::milliseconds>(
                            std::chrono::steady_clock::now() - reserve_start).count() << "\n";
        }
    }

    void ReserveWorstCaseGraph(llama_context *ctx)
    {
        auto log_gpu_memory = [](const char *phase)
        {
            ggml_backend_dev_t gpu = ggml_backend_dev_by_type(GGML_BACKEND_DEVICE_TYPE_GPU);
            if (!gpu)
            {
                My_Log{} << "[LLAMACpp][memory] phase=" << phase << " gpu=unavailable\n";
                return;
            }
            size_t free = 0;
            size_t total = 0;
            ggml_backend_dev_memory(gpu, &free, &total);
            My_Log{} << "[LLAMACpp][memory] phase=" << phase
                     << " free_bytes=" << free << " total_bytes=" << total << "\n";
        };
        log_gpu_memory("reserve_before");
        llama_token warmup_tok = llama_vocab_bos(vocab);
        if (warmup_tok == LLAMA_TOKEN_NULL)
        {
            warmup_tok = llama_vocab_eos(vocab);
        }
        if (warmup_tok == LLAMA_TOKEN_NULL)
        {
            My_Log{My_Log::Level::kWarning}
                    << "[LLAMACpp] worst-case graph reserve skipped: vocab has neither BOS nor EOS\n";
            return;
        }

        My_Log{} << "[LLAMACpp] worst-case graph reserve: warmup decode\n";
        const int rc = llama_decode(ctx, llama_batch_get_one(&warmup_tok, 1));
        llama_memory_clear(llama_get_memory(ctx), false);
        llama_perf_context_reset(ctx);
        if (rc != 0)
        {
            throw std::runtime_error("worst-case graph reserve failed: llama_decode returned " +
                                     std::to_string(rc));
        }
        My_Log{} << "[LLAMACpp] worst-case graph reserve: done\n";
        log_gpu_memory("reserve_after");
    }

    bool Query(const std::string &prompt,
               const std::function<bool(std::string &)> &callback,
               const std::function<bool()> &prefill_heartbeat,
               const char *query_type, bool is_aux_inference,
               const std::atomic<uint64_t> &stop_epoch, uint64_t entry_epoch)
    {
#if defined(_WIN32)
        if (g_disable_omp_spin.load() && std::getenv("GENIE_KEEP_OMP_SPIN") == nullptr)
        {
            DisableOpenMpSpinWait();
        }
#endif
        auto t_query_start = std::chrono::steady_clock::now();

        std::string prompt_prefix = prompt.substr(0, std::min(prompt.size(), size_t(100)));
        for (auto &c : prompt_prefix) if (c == '\n') c = ' ';

        My_Log{} << "[LLAMACpp] " << query_type << " Query START"
                 << " | prompt_chars=" << prompt.size()
                 << " | prompt_prefix=\"" << prompt_prefix << "\""
                 << " @" << My_Log::GetTimeString() << "\n";

        if (!is_aux_inference)
        {
            const auto &sampling_params = params_.sampling;
            std::string draft_fields;
            if (is_speculative_)
            {
                draft_fields = " | draft_n_max=" + std::to_string(params_.speculative.draft.n_max)
                             + " | draft_p_min=" + std::to_string(params_.speculative.draft.p_min);
            }
            My_Log{} << "[LLAMACpp] " << query_type << " Sampler"
                     << " | temp=" << sampling_params.temp
                     << " | top_k=" << sampling_params.top_k
                     << " | top_p=" << sampling_params.top_p
                     << " | min_p=" << sampling_params.min_p
                     << " | penalty_repeat=" << sampling_params.penalty_repeat
                     << " | penalty_last_n=" << sampling_params.penalty_last_n
                     << " | seed=" << sampling_params.seed
                     << " | speculative=" << (is_speculative_ ? 1 : 0)
                     << draft_fields << "\n";
        }

        {
            std::lock_guard<std::mutex> lk(m);
            done = false;
        }
        const auto is_stop_requested = [&stop_epoch, entry_epoch]()
        {
            return stop_epoch.load() != entry_epoch;
        };

        stopped_by_output_limit_ = false;
        stopped_by_repeat_guard_ = false;
        if (!is_aux_inference)
        {
            std::lock_guard<std::mutex> metrics_lock(trace_metrics_mutex_);
            last_trace_metrics_ = nullptr;
        }
        int n_generated = 0;
        bool should_stop = false;

        n_past = 0;
        n_consumed = 0;
        embd.clear();
        embd_inp.clear();

        common_sampler_reset(smpl);

        llama_context *ctx = llama_init->context();
        llama_memory_t mem = llama_get_memory(ctx);
        llama_context *ctx_dft = (is_speculative_ && params_.speculative.draft.ctx_dft)
                ? params_.speculative.draft.ctx_dft : nullptr;
        const bool prefix_cache_on = g_llama_prefix_cache_enabled.load() && !is_aux_inference;
        const bool had_prefix_cache = prefix_cache_valid_;
        prefix_cache_valid_ = false;

        llama_perf_context_reset(ctx);

        const int n_ctx = llama_n_ctx(ctx);

        const bool add_bos = llama_vocab_get_add_bos(vocab) && !params_.use_jinja;
        if (!pretokenized_.empty() && llama_vocab_type(vocab) == LLAMA_VOCAB_TYPE_BPE
            && !llama_vocab_get_add_bos(vocab) && !llama_vocab_get_add_eos(vocab))
        {
            embd_inp = std::move(pretokenized_);
        }
        else
        {
            embd_inp = common_tokenize(ctx, prompt, true, true);
        }
        pretokenized_.clear();

        if (embd_inp.empty())
        {

            if (add_bos)
            {
                embd_inp.push_back(llama_vocab_bos(vocab));
            }
            else
            {
                My_Log{My_Log::Level::kError} << "[LLAMACpp] " << query_type << " input is empty\n";
                std::lock_guard<std::mutex> lk(m);
                done = true;
                cv.notify_one();
                return false;
            }
        }

        My_Log{} << "[LLAMACpp] " << query_type
                 << " Tokenization done: " << embd_inp.size() << " tokens (add_bos=" << add_bos << ")\n";

        int n_keep;
        if (params_.n_keep < 0 || params_.n_keep > (int) embd_inp.size())
        {
            n_keep = (int) embd_inp.size();
        }
        else
        {
            n_keep = params_.n_keep + (add_bos ? 1 : 0);
        }

        int n_remain = params_.n_predict;

        bool prefill_done = false;
        int64_t t_prefill_start_ms = 0;
        int64_t t_prefill_end_ms = 0;
        int total_prefill_tokens = 0;
        int total_decode_batches = 0;
        int64_t t_gen_start_ms = 0;
        std::string generated_text_buf;
        int64_t n_draft_proposed_total = 0;
        int64_t n_draft_accepted_total = 0;
        std::vector<int64_t> draft_accept_hist;
        int64_t spec_draft_ms = 0;
        int64_t spec_verify_ms = 0;
        int64_t spec_post_ms = 0;
        int64_t spec_readback_ms = 0;
        int64_t spec_rounds = 0;

        auto t_last_prefill_heartbeat = std::chrono::steady_clock::now();
        constexpr int64_t kPrefillHeartbeatIntervalMs = 5000;

        Utf8StreamProcessor token_utf8_processor([&](std::string &complete_chars)
                                                  {
                                                      if (!callback(complete_chars))
                                                      {
                                                          should_stop = true;
                                                      }
                                                  });

        const int effective_prompt_len = is_speculative_
                ? std::max(0, (int) embd_inp.size() - 1)
                : (int) embd_inp.size();
        const int draft_swa = ctx_dft ? llama_model_n_swa(llama_get_model(ctx_dft)) : 0;
        const int draft_inject_from = draft_swa > 0 ? effective_prompt_len - draft_swa - 256 : 0;
        bool switch_to_speculative = false;
        bool eog_hit = false;

        int n_reuse = 0;
        if (prefix_cache_on && had_prefix_cache && effective_prompt_len > 1)
        {
            n_reuse = MatchPrefixCache(ctx, ctx_dft, effective_prompt_len - 1);
        }
        if (skip_checkpoint_save_ && n_reuse == 0)
        {
            prefix_cache_valid_ = had_prefix_cache;
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACpp] " << query_type
                << " internal retry found no reusable checkpoint; abandoning it to keep the prefix cache\n";
            std::lock_guard<std::mutex> lk(m);
            done = true;
            cv.notify_one();
            return false;
        }
        if (n_reuse == 0)
        {
            prefix_ckpts_.clear();
            prefix_cache_tokens_.clear();
            ResetPosMap();
            llama_memory_clear(mem, false);
            if (ctx_dft)
            {
                llama_memory_clear(llama_get_memory(ctx_dft), false);
            }
        }
        else
        {
            for (int i = 0; i < n_reuse; ++i)
            {
                common_sampler_accept(smpl, embd_inp[i], false);
            }
            n_past = n_reuse;
            n_consumed = n_reuse;
            prefix_cache_valid_ = true;
        }
        int ckpt_end = prefix_cache_on ? FindCheckpointPos(effective_prompt_len, n_reuse, 1) : -1;
        if (prefix_cache_on) {
            const bool harmony_prompt = harmony_start_token_ != LLAMA_TOKEN_NULL;
            const std::vector<const char *> end_texts = harmony_prompt
                    ? std::vector<const char *>{"<|end|>", "<|call|>"}
                    : std::vector<const char *>{"<|im_end|>"};
            std::vector<llama_token> end_tokens;
            for (const char *end_text : end_texts) {
                const auto end_token = common_tokenize(ctx, end_text, false, true);
                if (end_token.size() == 1) {
                    end_tokens.push_back(end_token[0]);
                }
            }
            if (!end_tokens.empty()) {
                const llama_token bos = llama_vocab_bos(vocab);
                llama_token msg_start = LLAMA_TOKEN_NULL;
                for (int i = 0; i < effective_prompt_len; ++i) {
                    if (IsMessageStartToken(embd_inp[i], bos)) {
                        msg_start = embd_inp[i];
                        break;
                    }
                }
                int last_msg_start = -1;
                if (msg_start != LLAMA_TOKEN_NULL) {
                    for (int i = 0; i < effective_prompt_len; ++i) {
                        if (embd_inp[i] == msg_start)
                            last_msg_start = i;
                    }
                }
                int tail_start = -1;
                for (int i = last_msg_start - 1; i >= 0; --i) {
                    if (std::find(end_tokens.begin(), end_tokens.end(), embd_inp[i]) != end_tokens.end()) {
                        tail_start = i + 1;
                        break;
                    }
                }
                const int min_tail_gap = harmony_prompt ? 0 : 1;
                if (tail_start >= 0 && last_msg_start - tail_start > min_tail_gap)
                    ckpt_end = tail_start;
            }
        }
        std::vector<int> ckpt_points = prefix_cache_on
                ? FindHeadCheckpointPos(effective_prompt_len, n_reuse, ckpt_end) : std::vector<int>{};
        std::string head_str;
        int memo_hint_pos = -1;
        if (prefix_cache_on && prefix_ckpt_hint_bytes_ > 0 && g_llama_prefix_head_checkpoints.load() >= 2)
        {
            size_t cum = 0;
            int covered = 0;
            for (int i = 0; i < effective_prompt_len; ++i)
            {
                char piece_buf[64];
                cum += static_cast<size_t>(std::abs(
                        llama_token_to_piece(vocab, embd_inp[i], piece_buf, sizeof(piece_buf), 0, true)));
                if (cum > prefix_ckpt_hint_bytes_)
                {
                    break;
                }
                covered = i + 1;
            }
            covered -= 8;
            if (covered > 0 && (ckpt_end <= 0 || covered < ckpt_end))
            {
                memo_hint_pos = covered;
                ckpt_points.erase(std::remove_if(ckpt_points.begin(), ckpt_points.end(),
                                                 [&](int p) { return p > memo_hint_pos; }),
                                  ckpt_points.end());
                if (memo_hint_pos > n_reuse)
                {
                    ckpt_points.push_back(memo_hint_pos);
                }
            }
        }
        for (size_t i = 0; i < ckpt_points.size(); ++i)
        {
            head_str += (i ? "," : "") + std::to_string(ckpt_points[i]);
        }
        if (prefix_cache_on && harmony_start_token_ != LLAMA_TOKEN_NULL)
        {
            const int ckpt_prev = FindCheckpointPos(effective_prompt_len, n_reuse, 2);
            if (ckpt_prev > n_reuse && ckpt_prev < ckpt_end &&
                std::find(ckpt_points.begin(), ckpt_points.end(), ckpt_prev) == ckpt_points.end())
            {
                ckpt_points.push_back(ckpt_prev);
            }
        }
        if (ckpt_end > n_reuse)
        {
            ckpt_points.push_back(ckpt_end);
        }
        if (skip_checkpoint_save_)
        {
            ckpt_points.clear();
            My_Log{} << "[LLAMACpp] " << query_type << " checkpoint saving skipped for this internal retry\n";
        }
        My_Log{} << "[LLAMACpp] " << query_type
                 << " Prefix cache: enabled=" << prefix_cache_on
                 << " | reused_tokens=" << n_reuse
                 << " | checkpoint_at=" << ckpt_end
                 << " | head_checkpoints=" << head_str
                 << " | prompt_tokens=" << embd_inp.size() << "\n";

        bool think_in_progress = false;
        int think_token_start = -1;
        bool think_force_closing = false;
        std::vector<llama_token> think_force_tokens;
        const int ctx_left_for_output = std::max(1, n_ctx - (int) embd_inp.size());
        const int max_output_tokens = max_length_ > 0 ? std::min(max_length_, ctx_left_for_output) : ctx_left_for_output;
        int32_t think_budget_tokens = params_.sampling.reasoning_budget_tokens;
        if (!is_aux_inference && think_time_budget_s_ > 0)
        {
            const double tg_rate = last_decode_tok_s_ > 0.0 ? last_decode_tok_s_ : 10.0;
            int64_t budget = (int64_t) (tg_rate * think_time_budget_s_);
            const int64_t ctx_left = (int64_t) n_ctx - (int64_t) embd_inp.size() - think_ctx_reserve_;
            if (think_max_tokens_ > 0)
            {
                budget = std::min<int64_t>(budget, think_max_tokens_);
            }
            budget = std::max<int64_t>(budget, think_min_tokens_);

            const int64_t pre_floor_budget = std::max<int64_t>(0, std::min(budget, ctx_left));
            think_budget_tokens = think_budget_floor::ApplyThinkBudgetFloor(
                budget, ctx_left, think_min_tokens_, think_force_min_floor_);
            think_in_progress = true;
            think_token_start = 0;
            static const std::string kOpenThink = "<think>\n";
            generated_text_buf += kOpenThink;
            token_utf8_processor.processStream(kOpenThink.data(), kOpenThink.size());
            My_Log{} << "[LLAMACpp] " << query_type << " adaptive think budget=" << think_budget_tokens
                     << " (tg_rate=" << tg_rate << ", time_budget_s=" << think_time_budget_s_
                     << ", ctx_left=" << ctx_left << ")\n";
            if (think_force_min_floor_ && think_budget_tokens > pre_floor_budget)
            {
                My_Log{My_Log::Level::kInfo}
                    << "[LLAMACpp] " << query_type
                    << " forced-unblock think budget floor applied: would be clamped to "
                    << pre_floor_budget << ", floored to " << think_budget_tokens
                    << " (本轮由限流死锁兜底强制放行，给予最小保底思考预算)\n";
            }
        }

        size_t last_piece_chars = 0;
        think_tag_latch::Latch think_open_tag{"<think>"};
        think_tag_latch::Latch think_close_tag{"</think>"};
        auto emit_generated_token = [&](llama_token id) -> bool
        {
            std::string token_str = common_token_to_piece(ctx, id, params_.special);
            last_piece_chars = degenerate_repeat_guard::CountUtf8Chars(token_str);

            if (token_str == "<|im_end|>")
            {
                eog_hit = true;
                return false;
            }

            generated_text_buf += token_str;
            token_utf8_processor.processStream(token_str.data(), token_str.size());
            if (should_stop)
            {
                return false;
            }
            n_generated++;
            if (think_budget_tokens >= 0)
            {
                if (!think_in_progress)
                {
                    if (think_open_tag.Seen(generated_text_buf))
                    {
                        think_in_progress = true;
                        think_token_start = n_generated;
                    }
                }
                else if (think_close_tag.Seen(generated_text_buf))
                {
                    think_in_progress = false;
                }
                else if (!think_force_closing && n_generated - think_token_start >= think_budget_tokens)
                {
                    std::string force_text = params_.sampling.reasoning_budget_message;
                    if (force_text.empty())
                    {
                        force_text = "\n\nConsidering the time constraints, I will give the final answer directly based on the analysis above.\n";
                    }
                    force_text += "</think>\n\n";
                    think_force_tokens = common_tokenize(ctx, force_text, false, true);
                    think_force_closing = !think_force_tokens.empty();
                    think_in_progress = false;
                    My_Log{My_Log::Level::kWarning}
                        << "[LLAMACpp] " << query_type
                        << " Reasoning budget (" << think_budget_tokens
                        << " tokens) exceeded after " << n_generated
                        << " total generated tokens. Forcing </think> close." << std::endl;
                }
            }
            if (n_generated >= max_output_tokens)
            {
                My_Log{My_Log::Level::kWarning}
                    << "[LLAMACpp] " << query_type
                    << " Generated " << n_generated
                    << " tokens, reached max output limit " << max_output_tokens
                    << ". Stopping generation." << std::endl;
                stopped_by_output_limit_ = true;
                should_stop = true;
                return false;
            }
            if (llama_vocab_is_eog(vocab, id))
            {
                eog_hit = true;
                return false;
            }
            return true;
        };

        degenerate_repeat_guard::StreamGuard repeat_guard(
                g_degenerate_repeat_guard_enabled.load(),
                std::max(0, g_degenerate_repeat_guard_max_period.load()),
                static_cast<size_t>(std::max(0, g_degenerate_repeat_guard_min_span_bytes.load())));

        auto guarded_emit = [&](llama_token id) -> bool
        {
            if (!emit_generated_token(id))
            {
                return false;
            }
            const auto decision = repeat_guard.Observe(static_cast<int32_t>(id), last_piece_chars);
            if (!decision.abort)
            {
                return true;
            }
            stopped_by_repeat_guard_ = true;
            should_stop = true;
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACpp] " << query_type
                << " Degenerate repeat guard stopped period=" << decision.period
                << " span_chars=" << decision.span_chars
                << " n_generated=" << n_generated << "\n";
            return false;
        };

        while (n_remain != 0)
        {
            if (is_stop_requested())
            {
                should_stop = true;
                My_Log{My_Log::Level::kWarning}
                    << "[LLAMACpp] " << query_type << " Query interrupted by Stop() after "
                    << n_generated << " tokens\n";
                break;
            }
            if (!embd.empty())
            {
                int max_embd_size = n_ctx - 4;
                if ((int) embd.size() > max_embd_size)
                {
                    embd.resize(max_embd_size);
                }

                if (n_past + (int) embd.size() >= n_ctx)
                {
                    if (pos_map_active_ || !llama_memory_can_shift(mem))
                    {
                        My_Log{My_Log::Level::kWarning}
                            << "[LLAMACpp] " << query_type
                            << " Context limit reached on non-shiftable memory (n_past=" << n_past
                            << ", n_ctx=" << n_ctx << "). Stopping generation.\n";
                        stopped_by_output_limit_ = true;
                        should_stop = true;
                        ckpt_points.clear();
                        prefix_cache_valid_ = false;
                        break;
                    }
                    const int n_left = n_past - n_keep;
                    const int n_discard = n_left / 2;
                    llama_memory_seq_rm(mem, 0, n_keep, n_keep + n_discard);
                    llama_memory_seq_add(mem, 0, n_keep + n_discard, n_past, -n_discard);
                    n_past -= n_discard;
                    ckpt_points.clear();
                    prefix_cache_valid_ = false;
                    My_Log{My_Log::Level::kWarning}
                        << "[LLAMACpp] " << query_type
                        << " Context overflow: discarded " << n_discard << " tokens, n_past=" << n_past << "\n";
                }

                if (!prefill_done && t_prefill_start_ms == 0)
                {
                    t_prefill_start_ms = now_ms();
                }

                if (llama_decode(ctx, llama_batch_get_one(embd.data(), (int) embd.size())))
                {
                    My_Log{My_Log::Level::kError} << "[LLAMACpp] " << query_type << " llama_decode FAILED\n";
                    prefix_cache_valid_ = false;
                    {
                        std::lock_guard<std::mutex> lk(m);
                        done = true;
                    }
                    cv.notify_all();
                    return false;
                }

                if (is_speculative_ && (prefill_done || n_past + (int) embd.size() > draft_inject_from))
                {
                    common_batch batch_chunk(ctx);
                    for (size_t i = 0; i < embd.size(); ++i)
                    {
                        batch_chunk.add(embd[i], (llama_pos) RealPos(n_past + (int) i), {0}, false);
                    }
                    const bool widen_draft_threads = ctx_dft && !prefill_done &&
                                                     params_.speculative.draft.cpuparams_batch.n_threads > 0 &&
                                                     params_.cpuparams_batch.n_threads >
                                                         params_.speculative.draft.cpuparams_batch.n_threads;
                    if (widen_draft_threads)
                    {
                        llama_set_n_threads(ctx_dft, params_.speculative.draft.cpuparams.n_threads,
                                            params_.cpuparams_batch.n_threads);
                    }
                    common_speculative_process(spec_.get(), batch_chunk);
                    if (widen_draft_threads)
                    {
                        llama_set_n_threads(ctx_dft, params_.speculative.draft.cpuparams.n_threads,
                                            params_.speculative.draft.cpuparams_batch.n_threads);
                    }
                }

                n_past += (int) embd.size();
                total_decode_batches++;

                if (prefix_cache_on && !prefill_done &&
                    std::find(ckpt_points.begin(), ckpt_points.end(), n_past) != ckpt_points.end())
                {
                    SavePrefixCheckpoint(ctx, ctx_dft, n_past, nullptr, n_past == memo_hint_pos);
                }

                if (!prefill_done)
                {
                    total_prefill_tokens += (int) embd.size();

                    if (prefill_heartbeat)
                    {
                        auto t_now_hb = std::chrono::steady_clock::now();
                        int64_t elapsed_hb = std::chrono::duration_cast<std::chrono::milliseconds>(
                            t_now_hb - t_last_prefill_heartbeat).count();
                        if (elapsed_hb >= kPrefillHeartbeatIntervalMs)
                        {
                            t_last_prefill_heartbeat = t_now_hb;
                            My_Log{} << "[LLAMACpp] " << query_type
                                     << " Prefill heartbeat: batch #" << total_decode_batches
                                     << ", n_past=" << n_past
                                     << ", elapsed_ms=" << elapsed_hb << "\n";
                            if (!prefill_heartbeat())
                            {
                                My_Log{My_Log::Level::kWarning}
                                    << "[LLAMACpp] " << query_type
                                    << " Prefill aborted: connection broken at n_past=" << n_past
                                    << " (batch #" << total_decode_batches << ")\n";
                                {
                                    std::lock_guard<std::mutex> lk(m);
                                    done = true;

                                    cv.notify_one();
                                }
                                return false;
                            }
                        }
                    }
                }
            }

            embd.clear();

            bool is_generated_token = false;
            if (effective_prompt_len <= n_consumed)
            {
                if (!prefill_done)
                {
                    prefill_done = true;
                    t_prefill_end_ms = now_ms();
                    t_gen_start_ms = t_prefill_end_ms;
                }

                if (is_speculative_)
                {
                    switch_to_speculative = true;
                    break;
                }

                llama_token id;
                if (think_force_closing && !think_force_tokens.empty())
                {
                    id = think_force_tokens.front();
                    think_force_tokens.erase(think_force_tokens.begin());
                    if (think_force_tokens.empty())
                    {
                        think_force_closing = false;
                    }
                }
                else
                {
                    id = common_sampler_sample(smpl, ctx, -1);
                }
                common_sampler_accept(smpl, id, true);
                embd.push_back(id);
                is_generated_token = true;
                --n_remain;
            }
            else
            {
                while (effective_prompt_len > n_consumed)
                {
                    embd.push_back(embd_inp[n_consumed]);
                    common_sampler_accept(smpl, embd_inp[n_consumed], false);
                    ++n_consumed;
                    if ((int) embd.size() == params_.n_batch ||
                        std::find(ckpt_points.begin(), ckpt_points.end(), n_consumed) != ckpt_points.end())
                    {
                        break;
                    }
                }
            }

            if (is_generated_token)
            {
                for (auto id: embd)
                {
                    if (!guarded_emit(id))
                    {
                        break;
                    }
                }
            }

            if (should_stop)
            {
                My_Log{}.original(true) << "\n\n";
                My_Log{} << "[LLAMACpp] " << query_type
                         << " Query stopped by callback/limit after " << n_generated << " tokens\n";
                break;
            }

            if (eog_hit)
            {
                My_Log{}.original(true) << "\n";
                My_Log{} << "[LLAMACpp] " << query_type
                         << " EOG token detected after " << n_generated << " tokens. Stopping.\n";
                break;
            }
        }

        if (switch_to_speculative)
        {
            constexpr llama_seq_id kSpecSeqId = 0;
            llama_token id_last = embd_inp.back();
            llama_tokens spec_prompt(embd_inp.begin(), embd_inp.end() - 1);
            llama_tokens draft;
            const int n_draft_max = std::max(1, params_.speculative.draft.n_max);

            common_speculative_begin(spec_.get(), kSpecSeqId, spec_prompt);

            llama_batch batch_tgt = llama_batch_init(params_.n_batch, 0, 1);
            common_batch spec_batch_tgt(ctx);
            auto add_batch_token = [](llama_batch &batch, llama_token id, llama_pos pos, llama_seq_id seq_id, bool logits)
            {
                const int32_t index = batch.n_tokens++;
                batch.token[index] = id;
                batch.pos[index] = pos;
                batch.n_seq_id[index] = 1;
                batch.seq_id[index][0] = seq_id;
                batch.logits[index] = logits;
            };
            bool decode_failed = false;

            while (n_remain != 0)
            {
                if (is_stop_requested())
                {
                    should_stop = true;
                    My_Log{My_Log::Level::kWarning}
                        << "[LLAMACpp] " << query_type << " Speculative query interrupted by Stop() after "
                        << n_generated << " tokens\n";
                    break;
                }
                if (n_past + 1 + n_draft_max >= n_ctx)
                {
                    My_Log{My_Log::Level::kWarning}
                        << "[LLAMACpp] " << query_type
                        << " Context limit reached (n_past=" << n_past << ", n_ctx=" << n_ctx
                        << "). Stopping generation." << std::endl;
                    stopped_by_output_limit_ = true;
                    should_stop = true;
                    break;
                }

                if (think_force_closing && !think_force_tokens.empty())
                {
                    llama_token forced_id = think_force_tokens.front();
                    think_force_tokens.erase(think_force_tokens.begin());
                    if (think_force_tokens.empty())
                    {
                        think_force_closing = false;
                    }

                    batch_tgt.n_tokens = 0;
                    spec_batch_tgt.clear();
                    add_batch_token(batch_tgt, id_last, RealPos(n_past), kSpecSeqId, true);
                    spec_batch_tgt.add(id_last, RealPos(n_past), kSpecSeqId, true);
                    ++n_past;
                    if (llama_decode(ctx, batch_tgt))
                    {
                        My_Log{My_Log::Level::kError}
                            << "[LLAMACpp] " << query_type << " forced-close llama_decode FAILED\n";
                        decode_failed = true;
                        break;
                    }
                    common_speculative_process(spec_.get(), spec_batch_tgt);
                    common_sampler_accept(smpl, forced_id, true);
                    spec_prompt.push_back(id_last);
                    id_last = forced_id;
                    --n_remain;
                    if (!emit_generated_token(id_last))
                    {
                        break;
                    }
                    continue;
                }

                if (draft.empty())
                {
                    common_speculative_get_draft_params(spec_.get(), kSpecSeqId) = {
                                            true,
                                            n_draft_max,
                                            RealPos(n_past),
                                            id_last,
                                            &spec_prompt,
                                            &draft,
                    };
                    const int64_t t_draft0 = now_ms();
                    common_speculative_draft(spec_.get());
                    spec_draft_ms += now_ms() - t_draft0;
                    n_draft_proposed_total += (int64_t) draft.size();

                    if (params_.speculative.draft.ctx_dft)
                    {
                        llama_memory_seq_rm(llama_get_memory(params_.speculative.draft.ctx_dft), kSpecSeqId, RealPos(n_past), -1);
                    }
                }

                batch_tgt.n_tokens = 0;
                spec_batch_tgt.clear();
                add_batch_token(batch_tgt, id_last, RealPos(n_past), kSpecSeqId, true);
                spec_batch_tgt.add(id_last, RealPos(n_past), kSpecSeqId, true);
                ++n_past;
                for (size_t i = 0; i < draft.size(); ++i)
                {
                    add_batch_token(batch_tgt, draft[i], RealPos(n_past + (int) i), kSpecSeqId, true);
                    spec_batch_tgt.add(draft[i], RealPos(n_past + (int) i), kSpecSeqId, true);
                }

                const int64_t t_verify0 = now_ms();
                if (llama_decode(ctx, batch_tgt))
                {
                    My_Log{My_Log::Level::kError}
                        << "[LLAMACpp] " << query_type << " speculative llama_decode FAILED\n";
                    decode_failed = true;
                    break;
                }
                const int64_t t_verify1 = now_ms();
                spec_verify_ms += t_verify1 - t_verify0;
                ++spec_rounds;

                common_speculative_process(spec_.get(), spec_batch_tgt);
                const int64_t t_readback1 = now_ms();
                spec_readback_ms += t_readback1 - t_verify1;

                auto ids = common_sampler_sample_and_accept_n(smpl, ctx, draft);
                spec_post_ms += now_ms() - t_readback1;
                common_speculative_accept(spec_.get(), kSpecSeqId, (uint16_t) (ids.size() - 1));
                n_draft_accepted_total += (int64_t) ids.size() - 1;
                if (draft_accept_hist.size() < ids.size())
                {
                    draft_accept_hist.resize(ids.size(), 0);
                }
                draft_accept_hist[ids.size() - 1]++;
                n_past += (int) ids.size() - 1;

                bool stop_now = false;
                for (size_t j = 0; j < ids.size(); ++j)
                {
                    const llama_token next_id = ids[j];
                    spec_prompt.push_back(id_last);
                    id_last = next_id;
                    --n_remain;
                    if (!guarded_emit(id_last))
                    {
                        stop_now = true;
                        break;
                    }
                }

                draft.clear();
                llama_memory_seq_rm(mem, kSpecSeqId, RealPos(n_past), -1);
                if (params_.speculative.draft.ctx_dft)
                {
                    llama_memory_seq_rm(llama_get_memory(params_.speculative.draft.ctx_dft), kSpecSeqId, RealPos(n_past), -1);
                }

                if (stop_now || n_remain == 0)
                {
                    break;
                }
            }

            llama_batch_free(batch_tgt);

            if (!decode_failed && eog_hit && prefix_cache_on && !is_aux_inference && !skip_checkpoint_save_
                && (int) spec_prompt.size() == n_past)
            {
                SavePrefixCheckpoint(ctx, ctx_dft, n_past, &spec_prompt);
            }

            if (decode_failed)
            {
                prefix_cache_valid_ = false;
                std::lock_guard<std::mutex> lk(m);
                done = true;
                cv.notify_one();
                return false;
            }

            if (should_stop)
            {
                My_Log{}.original(true) << "\n\n";
                My_Log{} << "[LLAMACpp] " << query_type
                         << " Query stopped by callback/limit after " << n_generated << " tokens\n";
            }
            else if (eog_hit)
            {
                My_Log{}.original(true) << "\n";
                My_Log{} << "[LLAMACpp] " << query_type
                         << " EOG token detected after " << n_generated << " tokens. Stopping.\n";
            }
        }

        auto t_query_end = std::chrono::steady_clock::now();
        int64_t total_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
            t_query_end - t_query_start).count();
        int64_t gen_elapsed_ms = (t_gen_start_ms > 0) ? (now_ms() - t_gen_start_ms) : 0;
        double gen_rate = (gen_elapsed_ms > 0 && n_generated > 0) ?
            (n_generated * 1000.0 / gen_elapsed_ms) : 0.0;

        llama_perf_context_data perf_ctx = llama_perf_context(ctx);
        double prompt_rate_llama = (perf_ctx.t_p_eval_ms > 0) ?
            (perf_ctx.n_p_eval * 1000.0) / perf_ctx.t_p_eval_ms : 0.0;
        double gen_rate_llama = (perf_ctx.t_eval_ms > 0) ?
            (perf_ctx.n_eval * 1000.0) / perf_ctx.t_eval_ms : 0.0;

        std::ostringstream llama_perf_oss;
        if (spec_)
        {
            llama_perf_oss << "llama_prefill=n/a(spec) | llama_gen=n/a(spec)";
        }
        else
        {
            llama_perf_oss << "llama_prefill=" << std::fixed << std::setprecision(1) << prompt_rate_llama << " tok/s"
                           << " | llama_gen=" << std::fixed << std::setprecision(1) << gen_rate_llama << " tok/s";
        }

        const int64_t t_query_start_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
            t_query_start.time_since_epoch()).count();
        const int64_t ttft_ms = (t_gen_start_ms > 0) ? (t_gen_start_ms - t_query_start_ms) : -1;
        const int64_t prefill_ms = (prefill_done && t_prefill_end_ms > t_prefill_start_ms) ?
            (t_prefill_end_ms - t_prefill_start_ms) : 0;
        std::string accept_hist_str;
        for (size_t i = 0; i < draft_accept_hist.size(); ++i)
        {
            accept_hist_str += (i ? "," : "") + std::to_string(draft_accept_hist[i]);
        }

        My_Log{} << "[LLAMACpp] " << query_type << " Query DONE"
                 << " | total_ms=" << total_ms
                 << " | ttft_ms=" << ttft_ms
                 << " | prefill_ms=" << prefill_ms
                 << " | reused_tokens=" << n_reuse
                 << " | prefill_tokens=" << total_prefill_tokens
                 << " | gen_tokens=" << n_generated
                 << " | gen_rate=" << std::fixed << std::setprecision(1) << gen_rate << " tok/s"
                 << " | " << llama_perf_oss.str()
                 << (spec_ ? (" | draft_proposed=" + std::to_string(n_draft_proposed_total) +
                              " | draft_accepted=" + std::to_string(n_draft_accepted_total) +
                              " | spec_rounds=" + std::to_string(spec_rounds) +
                              " | accept_hist=[" + accept_hist_str + "]" +
                              " | draft_ms=" + std::to_string(spec_draft_ms) +
                              " | verify_ms=" + std::to_string(spec_verify_ms) +
                              " | readback_ms=" + std::to_string(spec_readback_ms) +
                              " | post_ms=" + std::to_string(spec_post_ms)) : std::string())
                 << (stopped_by_repeat_guard_ ? " | degenerate_repeat_guard=1" : "")
                 << "\n";

        My_Log{My_Log::Level::kInfo}
            << llama_mem::FormatReport("query_done", std::string("type=") + query_type +
                                                         " gen_tokens=" + std::to_string(n_generated) +
                                                         " prefill_tokens=" + std::to_string(total_prefill_tokens))
            << "\n";
        if (!is_aux_inference && embd_trimmer_.ready())
        {
            TrimEmbdPages();
        }

        if (is_aux_inference && !generated_text_buf.empty()) {
            My_Log{} << "[LLAMACpp] " << query_type
                     << " Full generated text: \"" << generated_text_buf << "\"\n";
        }

        if (is_aux_inference)
        {
            aux_ms_accum_ += total_ms;
            ++aux_calls_accum_;
        }
        else
        {
            double prefill_tok_s = (prefill_ms > 0 && total_prefill_tokens > 0) ?
                (total_prefill_tokens * 1000.0 / prefill_ms) : 0.0;

            json metrics = json::object();
            metrics["prompt_tokens"] = (int) embd_inp.size();
            metrics["gen_tokens"] = n_generated;
            metrics["prefix_reused_tokens"] = n_reuse;
            metrics["aux_ms"] = aux_ms_accum_;
            metrics["aux_calls"] = aux_calls_accum_;
            aux_ms_accum_ = 0;
            aux_calls_accum_ = 0;
            metrics["ttft_ms"] = ttft_ms;
            metrics["prefill_ms"] = prefill_ms;
            metrics["prefill_tokens"] = total_prefill_tokens;
            metrics["prefill_tok_s"] = prefill_tok_s;
            metrics["decode_ms"] = gen_elapsed_ms;
            metrics["decode_tok_s"] = gen_rate;
            if (spec_)
            {
                metrics["draft_proposed"] = n_draft_proposed_total;
                metrics["draft_accepted"] = n_draft_accepted_total;
                metrics["draft_acceptance_rate"] = (n_draft_proposed_total > 0) ?
                    ((double) n_draft_accepted_total / (double) n_draft_proposed_total) : 0.0;
                metrics["draft_accept_hist"] = draft_accept_hist;
                metrics["spec_rounds"] = spec_rounds;
                metrics["spec_draft_ms"] = spec_draft_ms;
                metrics["spec_verify_ms"] = spec_verify_ms;
                metrics["spec_post_ms"] = spec_post_ms;
                metrics["spec_readback_ms"] = spec_readback_ms;
            }
            else
            {
                metrics["draft_proposed"] = nullptr;
                metrics["draft_accepted"] = nullptr;
                metrics["draft_acceptance_rate"] = nullptr;
            }
            {
                std::lock_guard<std::mutex> metrics_lock(trace_metrics_mutex_);
                last_trace_metrics_ = metrics;
            }
            if (gen_rate > 0.0 && n_generated >= 16)
            {
                last_decode_tok_s_ = gen_rate;
            }
        }

        std::lock_guard<std::mutex> lk(m);
        done = true;
        cv.notify_one();
        return true;
    }

    void EnableEmbdTrim(const std::string &gguf_path)
    {
        uint64_t tensor_offset = 0;
        uint64_t tensor_size = 0;
        if (!llama_mem::LocateGgufTensor(gguf_path, "per_layer_token_embd.weight", tensor_offset, tensor_size))
        {
            My_Log{My_Log::Level::kWarning}
                << "[Mem] trim_embd_pages disabled: tensor per_layer_token_embd.weight not found in " << gguf_path
                << std::endl;
            return;
        }
        std::error_code size_ec;
        const uint64_t file_size = fs::file_size(gguf_path, size_ec);
        if (size_ec)
        {
            My_Log{My_Log::Level::kWarning}
                << "[Mem] trim_embd_pages disabled: cannot read file size of " << gguf_path << std::endl;
            return;
        }
        std::string note;
        if (!embd_trimmer_.Init(file_size, tensor_offset, tensor_size, note))
        {
            My_Log{My_Log::Level::kWarning} << "[Mem] trim_embd_pages disabled: " << note << std::endl;
            return;
        }
        My_Log{My_Log::Level::kInfo}
            << "[Mem] trim_embd_pages enabled: range=" << (embd_trimmer_.range_bytes() >> 20) << "MiB"
            << (note.empty() ? std::string() : " note=" + note) << "\n";
    }

    void TrimEmbdPages()
    {
        const llama_mem::ProcessCounters before = llama_mem::ReadProcessCounters();
        const llama_mem::EmbdTrimmer::Result trimmed = embd_trimmer_.Trim();
        std::ostringstream extra;
        extra << "ok=" << (trimmed.ok ? 1 : 0) << " range=" << (trimmed.bytes >> 20) << "MiB ms=" << std::fixed
              << std::setprecision(2) << trimmed.ms << " ws_before=" << (before.working_set >> 20)
              << "MiB error=" << trimmed.error;
        const std::string line = llama_mem::FormatReport("trim_embd", extra.str());
        if (trimmed.ok)
        {
            My_Log{My_Log::Level::kInfo} << line << "\n";
        }
        else
        {
            My_Log{My_Log::Level::kWarning} << line << std::endl;
        }
    }

    ~Impl()
    {
        {
            std::lock_guard<std::mutex> lk(m);
            done = true;
        }
        cv.notify_all();

        llama_context *ctx = llama_init ? llama_init->context() : nullptr;
        if (ctx)
        {
            llama_attach_threadpool(ctx, nullptr, nullptr);
        }

        if (threadpool)
        {
            ggml_threadpool_free_fn(threadpool);
            threadpool = nullptr;
        }
        if (threadpool_batch)
        {
            ggml_threadpool_free_fn(threadpool_batch);
            threadpool_batch = nullptr;
        }

        spec_.reset();
        draft_init_.reset();

        if (llama_init)
        {
            llama_init.reset();
            smpl = nullptr;
        }
    }

    LlamaBackendRef backend_ref_;
    llama_mem::InstanceBuffers mem_buffers_;
    common_params params_;
    llama_flash_attn_type draft_flash_attn_ = LLAMA_FLASH_ATTN_TYPE_AUTO;
    common_init_result_ptr llama_init;

    common_speculative_init_result_ptr draft_init_;
    common_speculative_ptr spec_;
    bool is_speculative_ = false;
    llama_mem::EmbdTrimmer embd_trimmer_;

    ggml_threadpool *(*ggml_threadpool_new_fn)(ggml_threadpool_params *){};

    void (*ggml_threadpool_free_fn)(ggml_threadpool *){};

    const llama_vocab *vocab = nullptr;
    std::vector<llama_token> pretokenized_;
    TokenSplitBoundary split_boundary_;
    llama_token harmony_start_token_ = LLAMA_TOKEN_NULL;
    common_sampler *smpl = nullptr;
    ggml_threadpool *threadpool_batch{};
    ggml_threadpool *threadpool{};

    int n_past = 0;
    int n_consumed = 0;

    std::vector<llama_token> embd;
    std::vector<llama_token> embd_inp;

    std::mutex m;
    std::condition_variable cv;
    bool done{true};

    int max_length_ = 0;
    bool stopped_by_output_limit_ = false;
    bool stopped_by_repeat_guard_ = false;

    mutable std::mutex trace_metrics_mutex_;
    json last_trace_metrics_ = nullptr;
    double last_decode_tok_s_ = 0.0;
    int think_time_budget_s_ = 0;
    int think_min_tokens_ = 0;
    int think_max_tokens_ = 0;
    int think_ctx_reserve_ = 0;

    bool think_force_min_floor_ = false;
    bool skip_checkpoint_save_ = false;
    size_t prefix_ckpt_hint_bytes_ = 0;
    int64_t aux_ms_accum_ = 0;
    int64_t aux_calls_accum_ = 0;

    struct PrefixCheckpoint
    {
        int pos = 0;
        bool memo_hint = false;
        std::vector<uint8_t> tgt;
        std::vector<uint8_t> dft;
        std::vector<uint8_t> spec;
    };

    bool prefix_cache_valid_ = false;
    std::vector<llama_token> prefix_cache_tokens_;
    std::vector<PrefixCheckpoint> prefix_ckpts_;

    std::vector<int> pos_of_;
    bool pos_map_active_ = false;
    int q_reuse_n_ = 0;
    int q_pos_base_ = 0;

    int RealPos(int idx) const
    {
        if (!pos_map_active_)
        {
            return idx;
        }
        return idx < q_reuse_n_ ? pos_of_[(size_t) idx] : q_pos_base_ + (idx - q_reuse_n_);
    }

    void ResetPosMap()
    {
        pos_map_active_ = false;
        pos_of_.clear();
        q_reuse_n_ = 0;
        q_pos_base_ = 0;
    }

    void SyncPosOf(int count)
    {
        if (!pos_map_active_)
        {
            return;
        }
        pos_of_.resize((size_t) count);
        for (int i = q_reuse_n_; i < count; ++i)
        {
            pos_of_[(size_t) i] = q_pos_base_ + (i - q_reuse_n_);
        }
    }

    void ClearPrefixCache()
    {
        prefix_cache_valid_ = false;
        prefix_cache_tokens_.clear();
        prefix_ckpts_.clear();
        ResetPosMap();
        n_past = 0;
        n_consumed = 0;
        if (llama_init && llama_init->context())
        {
            llama_memory_clear(llama_get_memory(llama_init->context()), false);
        }
        if (is_speculative_ && params_.speculative.draft.ctx_dft)
        {
            llama_memory_clear(llama_get_memory(params_.speculative.draft.ctx_dft), false);
        }
    }

    json GetLastQueryTraceMetrics() const
    {
        std::lock_guard<std::mutex> metrics_lock(trace_metrics_mutex_);
        return last_trace_metrics_;
    }

    static bool RecurrentRollbackMissing(const llama_model *mdl, const llama_context *c)
    {
        return (llama_model_is_recurrent(mdl) || llama_model_is_hybrid(mdl)) && llama_n_rs_seq(c) == 0;
    }

    static bool NeedsPartialState(llama_context *c)
    {
        const llama_model *mdl = llama_get_model(c);
        return llama_model_is_recurrent(mdl) || llama_model_is_hybrid(mdl) || llama_model_n_swa(mdl) > 0;
    }

    static bool SupportsAttnOnlyEvictModel(llama_context *c)
    {
        const llama_model *mdl = llama_get_model(c);
        return llama_model_is_recurrent(mdl) || llama_model_is_hybrid(mdl);
    }

    static bool SaveSeqState(llama_context *c, std::vector<uint8_t> &buf)
    {
        const size_t n = llama_state_seq_get_size_ext(c, 0, LLAMA_STATE_SEQ_FLAGS_PARTIAL_ONLY);
        if (n == 0)
        {
            return false;
        }
        buf.resize(n);
        return llama_state_seq_get_data_ext(c, buf.data(), buf.size(), 0, LLAMA_STATE_SEQ_FLAGS_PARTIAL_ONLY) > 0;
    }

    static bool RestoreSeqState(llama_context *c, const std::vector<uint8_t> &buf)
    {
        return !buf.empty() &&
               llama_state_seq_set_data_ext(c, buf.data(), buf.size(), 0, LLAMA_STATE_SEQ_FLAGS_PARTIAL_ONLY) > 0;
    }

    bool IsMessageStartToken(llama_token token, llama_token bos) const
    {
        if (token == bos)
        {
            return false;
        }
        if (harmony_start_token_ != LLAMA_TOKEN_NULL && token == harmony_start_token_)
        {
            return true;
        }
        return llama_vocab_is_control(vocab, token);
    }

    int FindCheckpointPos(int effective_prompt_len, int n_reuse, int nth) const
    {
        const llama_token bos = llama_vocab_bos(vocab);
        llama_token msg_start = LLAMA_TOKEN_NULL;
        for (int i = 0; i < effective_prompt_len; ++i)
        {
            if (IsMessageStartToken(embd_inp[i], bos))
            {
                msg_start = embd_inp[i];
                break;
            }
        }
        int pos = effective_prompt_len;
        if (msg_start != LLAMA_TOKEN_NULL)
        {
            int found = 0;
            for (int i = effective_prompt_len - 1; i > n_reuse; --i)
            {
                if (embd_inp[i] == msg_start)
                {
                    ++found;
                    if (found == nth)
                    {
                        pos = i;
                        break;
                    }
                }
            }
        }
        return pos > n_reuse ? pos : -1;
    }

    std::vector<int> FindHeadCheckpointPos(int effective_prompt_len, int n_reuse, int tail_pos) const
    {
        std::vector<int> out;
        const int n_head = g_llama_prefix_head_checkpoints.load();
        if (n_head <= 0 || tail_pos <= 0)
        {
            return out;
        }
        const llama_token bos = llama_vocab_bos(vocab);
        llama_token msg_start = LLAMA_TOKEN_NULL;
        int first = -1;
        for (int i = 0; i < effective_prompt_len; ++i)
        {
            if (IsMessageStartToken(embd_inp[i], bos))
            {
                msg_start = embd_inp[i];
                first = i;
                break;
            }
        }
        if (msg_start == LLAMA_TOKEN_NULL)
        {
            return out;
        }
        int seen = 0;
        for (int i = first + 1; i < tail_pos && seen < n_head; ++i)
        {
            if (embd_inp[i] == msg_start)
            {
                ++seen;
                if (i > n_reuse)
                {
                    out.push_back(i);
                }
            }
        }
        return out;
    }

    void SavePrefixCheckpoint(llama_context *c, llama_context *c_dft, int pos, const llama_tokens *tokens = nullptr,
                              bool memo_hint = false)
    {
        const auto t_save0 = std::chrono::steady_clock::now();
        PrefixCheckpoint ck;
        ck.pos = pos;
        ck.memo_hint = memo_hint;
        bool ok = !NeedsPartialState(c) || SaveSeqState(c, ck.tgt);
        if (ok && c_dft)
        {
            ok = !NeedsPartialState(c_dft) || SaveSeqState(c_dft, ck.dft);
        }
        if (!ok)
        {
            My_Log{My_Log::Level::kWarning} << "[LLAMACpp] Prefix checkpoint save failed at pos=" << pos << "\n";
            return;
        }
        if (spec_ && !common_speculative_get_state(spec_.get(), 0, ck.spec))
        {
            ck.spec.clear();
        }
        const int64_t save_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - t_save0).count();
        My_Log{} << "[LLAMACpp] Prefix checkpoint saved: pos=" << pos
                 << (memo_hint ? " (memo-stable)" : "")
                 << " | tgt_bytes=" << ck.tgt.size() << " | dft_bytes=" << ck.dft.size()
                 << " | save_ms=" << save_ms << "\n";
        if (memo_hint)
        {
            prefix_ckpts_.erase(std::remove_if(prefix_ckpts_.begin(), prefix_ckpts_.end(),
                                               [](const PrefixCheckpoint &old) { return old.memo_hint; }),
                                prefix_ckpts_.end());
        }
        prefix_ckpts_.push_back(std::move(ck));
        const size_t n_keep_head = (size_t) std::max(0, g_llama_prefix_head_checkpoints.load());
        if (prefix_ckpts_.size() > n_keep_head + 3)
        {
            prefix_ckpts_.erase(prefix_ckpts_.begin() + (long long) n_keep_head);
        }
        if (tokens)
            prefix_cache_tokens_.assign(tokens->begin(), tokens->begin() + pos);
        else
            prefix_cache_tokens_.assign(embd_inp.begin(), embd_inp.begin() + pos);
        SyncPosOf(pos);
        prefix_cache_valid_ = true;
    }

    int TryChunkReuse(llama_context *c, llama_context *c_dft, int limit, int n_norm, bool partial_dft)
    {
        const int n_cached = (int) prefix_cache_tokens_.size();
        const int n_cmp = std::min(n_cached, limit);
        int s = 0;
        while (s < n_cmp && prefix_cache_tokens_[(size_t) s] == embd_inp[(size_t) s])
        {
            ++s;
        }
        if (s < 64 || s >= n_cmp * 3 / 4)
        {
            return 0;
        }
        struct Chunk
        {
            int t0;
            int p0;
            int len;
        };
        constexpr int kKey = 48;
        std::vector<Chunk> chunks{{0, 0, s}};
        int cur_t = s;
        int cur_p = s;
        while (cur_p + kKey <= limit)
        {
            int j = -1;
            for (int x = cur_t; x + kKey <= n_cached; ++x)
            {
                if (prefix_cache_tokens_[(size_t) x] == embd_inp[(size_t) cur_p] &&
                    std::equal(prefix_cache_tokens_.begin() + x, prefix_cache_tokens_.begin() + x + kKey,
                               embd_inp.begin() + cur_p))
                {
                    j = x;
                    break;
                }
            }
            if (j < 0)
            {
                break;
            }
            int r = kKey;
            while (j + r < n_cached && cur_p + r < limit &&
                   prefix_cache_tokens_[(size_t) (j + r)] == embd_inp[(size_t) (cur_p + r)])
            {
                ++r;
            }
            chunks.push_back({j, cur_p, r});
            cur_t = j + r;
            cur_p += r;
        }
        if (chunks.size() < 2)
        {
            return 0;
        }
        const PrefixCheckpoint *best = nullptr;
        size_t best_chunk = 0;
        int best_new = 0;
        for (const auto &ck : prefix_ckpts_)
        {
            for (size_t k = 1; k < chunks.size(); ++k)
            {
                const Chunk &ch = chunks[k];
                if (ck.pos > ch.t0 && ck.pos <= ch.t0 + ch.len)
                {
                    const int cand = ch.p0 + (ck.pos - ch.t0);
                    if (cand > best_new)
                    {
                        best_new = cand;
                        best = &ck;
                        best_chunk = k;
                    }
                }
            }
        }
        if (!best || best_new > limit || best_new <= n_norm + 512)
        {
            return 0;
        }

        const int hit_pos = best->pos;
        auto pos_t = [&](int i) { return pos_map_active_ ? pos_of_[(size_t) i] : i; };
        std::vector<llama_token> kept_tokens;
        std::vector<int> kept_pos;
        std::vector<std::pair<int, int>> gaps;
        kept_tokens.reserve((size_t) best_new);
        kept_pos.reserve((size_t) best_new);
        int deleted_tokens = 0;
        const Chunk *prev_chunk = nullptr;
        for (size_t k = 0; k <= best_chunk; ++k)
        {
            const Chunk &ch = chunks[k];
            const int len = (k == best_chunk) ? (hit_pos - ch.t0) : ch.len;
            if (prev_chunk != nullptr)
            {
                const Chunk &pv = *prev_chunk;
                const int gap_a = pv.t0 + pv.len;
                const int gap_b = ch.t0;
                if (gap_b > gap_a)
                {
                    gaps.emplace_back(pos_t(gap_a), pos_t(gap_b - 1) + 1);
                    deleted_tokens += gap_b - gap_a;
                }
            }
            for (int x = 0; x < len; ++x)
            {
                kept_tokens.push_back(prefix_cache_tokens_[(size_t) (ch.t0 + x)]);
                kept_pos.push_back(pos_t(ch.t0 + x));
            }
            prev_chunk = &ch;
        }
        if ((int) kept_tokens.size() != best_new)
        {
            return 0;
        }
        const int tail_pos = kept_pos.back() + 1;

        bool ok = RestoreSeqState(c, best->tgt);
        llama_memory_t mem_t = llama_get_memory(c);
        for (const auto &g : gaps)
        {
            ok = ok && llama_memory_seq_rm(mem_t, 0, g.first, g.second);
        }
        ok = ok && llama_memory_seq_rm(mem_t, 0, tail_pos, -1);
        if (ok && c_dft)
        {
            ok = !partial_dft || RestoreSeqState(c_dft, best->dft);
            llama_memory_t mem_d = llama_get_memory(c_dft);
            for (const auto &g : gaps)
            {
                ok = ok && llama_memory_seq_rm(mem_d, 0, g.first, g.second);
            }
            ok = ok && llama_memory_seq_rm(mem_d, 0, tail_pos, -1);
        }
        if (!ok)
        {
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACpp] Attn-only evict reuse failed after state change, full prefill\n";
            ResetPosMap();
            return -1;
        }
        if (spec_ && !best->spec.empty())
        {
            common_speculative_set_state(spec_.get(), 0, best->spec);
        }

        std::vector<PrefixCheckpoint> remapped;
        for (auto &ck : prefix_ckpts_)
        {
            int np = -1;
            if (ck.pos <= s)
            {
                np = ck.pos;
            }
            else
            {
                for (size_t k = 1; k <= best_chunk; ++k)
                {
                    const Chunk &ch = chunks[k];
                    const int hi = (k == best_chunk) ? hit_pos : ch.t0 + ch.len;
                    if (ck.pos > ch.t0 && ck.pos <= hi)
                    {
                        np = ch.p0 + (ck.pos - ch.t0);
                        break;
                    }
                }
            }
            if (np < 0)
            {
                continue;
            }
            ck.pos = np;
            remapped.push_back(std::move(ck));
        }
        prefix_ckpts_ = std::move(remapped);
        const size_t n_keep_head = (size_t) std::max(0, g_llama_prefix_head_checkpoints.load());
        if (prefix_ckpts_.size() > n_keep_head + 1)
        {
            prefix_ckpts_.erase(prefix_ckpts_.begin() + (long long) n_keep_head, prefix_ckpts_.end() - 1);
        }
        prefix_cache_tokens_ = std::move(kept_tokens);
        pos_of_ = std::move(kept_pos);
        pos_map_active_ = true;
        q_reuse_n_ = best_new;
        q_pos_base_ = tail_pos;
        My_Log{} << "[LLAMACpp] Attn-only evict reuse: head=" << s << ", chunks=" << chunks.size()
                 << ", reused=" << best_new << " (normal=" << n_norm << "), dropped_tokens=" << deleted_tokens
                 << ", next_pos=" << tail_pos << "\n";
        return best_new;
    }

    int MatchPrefixCache(llama_context *c, llama_context *c_dft, int limit)
    {
        const bool partial_tgt = NeedsPartialState(c);
        const bool partial_dft = c_dft && NeedsPartialState(c_dft);
        const int n_cached = (int) prefix_cache_tokens_.size();
        if (pos_map_active_ && (int) pos_of_.size() != n_cached)
        {
            ResetPosMap();
            return 0;
        }
        int n = 0;
        const PrefixCheckpoint *hit = nullptr;
        if (partial_tgt || partial_dft)
        {
            for (auto it = prefix_ckpts_.rbegin(); it != prefix_ckpts_.rend(); ++it)
            {
                if (it->pos > 0 && it->pos <= limit && it->pos <= n_cached &&
                    std::equal(prefix_cache_tokens_.begin(), prefix_cache_tokens_.begin() + it->pos, embd_inp.begin()))
                {
                    n = it->pos;
                    hit = &*it;
                    break;
                }
            }
        }
        else
        {
            const int n_cmp = std::min(n_cached, limit);
            while (n < n_cmp && prefix_cache_tokens_[n] == embd_inp[n])
            {
                ++n;
            }
        }
        if (AttnOnlyEvictEnabled() && SupportsAttnOnlyEvictModel(c) && n_cached >= 1024)
        {
            const int n_chunk = TryChunkReuse(c, c_dft, limit, n, partial_dft);
            if (n_chunk != 0)
            {
                return n_chunk > 0 ? n_chunk : 0;
            }
        }
        if (n == 0)
        {
            const int n_cmp = std::min(n_cached, limit);
            int common = 0;
            while (common < n_cmp && prefix_cache_tokens_[common] == embd_inp[common])
            {
                ++common;
            }
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACpp] Prefix cache miss: mode="
                << ((partial_tgt || partial_dft) ? "partial" : "incremental")
                << ", n_cached=" << n_cached << ", limit=" << limit
                << ", common_prefix=" << common << "\n";
            return 0;
        }
        const int tail_pos = (pos_map_active_ && n > 0) ? pos_of_[(size_t) n - 1] + 1 : n;
        bool ok = !partial_tgt || RestoreSeqState(c, hit->tgt);
        ok = ok && llama_memory_seq_rm(llama_get_memory(c), 0, tail_pos, -1);
        if (ok && c_dft)
        {
            ok = !partial_dft || RestoreSeqState(c_dft, hit->dft);
            ok = ok && llama_memory_seq_rm(llama_get_memory(c_dft), 0, tail_pos, -1);
        }
        if (!ok)
        {
            My_Log{My_Log::Level::kWarning} << "[LLAMACpp] Prefix cache restore failed, full prefill\n";
            ResetPosMap();
            return 0;
        }
        if (pos_map_active_)
        {
            if (pos_of_[(size_t) n - 1] == n - 1)
            {
                ResetPosMap();
            }
            else
            {
                pos_of_.resize((size_t) n);
                q_reuse_n_ = n;
                q_pos_base_ = tail_pos;
            }
        }
        if (spec_ && hit && !hit->spec.empty())
        {
            common_speculative_set_state(spec_.get(), 0, hit->spec);
        }
        if (n < n_cached)
        {
            My_Log{} << "[LLAMACpp] Prefix cache fallback hit: pos=" << n << " (latest=" << n_cached << ")\n";
            const int n_cmp = std::min(n_cached, limit);
            int common = 0;
            while (common < n_cmp && prefix_cache_tokens_[common] == embd_inp[common])
            {
                ++common;
            }
            std::string detail;
            for (const auto &ck : prefix_ckpts_)
            {
                const char *state = ck.pos > limit      ? "over_limit"
                                    : ck.pos > n_cached ? "over_cached"
                                    : std::equal(prefix_cache_tokens_.begin(), prefix_cache_tokens_.begin() + ck.pos,
                                                 embd_inp.begin())
                                        ? "match"
                                        : "mismatch";
                detail += std::to_string(ck.pos) + ":" + state + " ";
            }
            My_Log{} << "[LLAMACpp] Prefix cache fallback detail: limit=" << limit << ", common_prefix=" << common
                     << ", checkpoints=" << detail << "\n";
        }
        prefix_ckpts_.erase(std::remove_if(prefix_ckpts_.begin(), prefix_ckpts_.end(),
                                           [n](const PrefixCheckpoint &ck) { return ck.pos > n; }),
                            prefix_ckpts_.end());
        const size_t n_keep_head = (size_t) std::max(0, g_llama_prefix_head_checkpoints.load());
        if (prefix_ckpts_.size() > n_keep_head + 1)
        {
            prefix_ckpts_.erase(prefix_ckpts_.begin() + (long long) n_keep_head, prefix_ckpts_.end() - 1);
        }
        prefix_cache_tokens_.resize(n);
        return n;
    }

private:
    static void RegisterLogAdapter()
    {
        llama_log_set([](ggml_log_level level, const char *text, void * /*user_data*/)
                    {
                        My_Log::Level mapped_level;
                        switch (level)
                        {
                            case GGML_LOG_LEVEL_ERROR:
                                mapped_level = My_Log::Level::kError;
                                break;
                            case GGML_LOG_LEVEL_WARN:
                                mapped_level = My_Log::Level::kWarning;
                                break;
                            case GGML_LOG_LEVEL_INFO:
                                mapped_level = My_Log::Level::kInfo;
                                break;
                            case GGML_LOG_LEVEL_DEBUG:
                                mapped_level = My_Log::Level::kDebug;
                                break;
                            default:
                                mapped_level = My_Log::Level::kInfo;
                                break;
                        }
                        llama_mem::ObserveLogLine(text);
                        My_Log{mapped_level} << text;
                    }, nullptr);
    }
};

namespace
{
constexpr uint64_t kMoeRecurrentStateBytes = 64ULL << 20;
constexpr uint64_t kMoeComputeBytesPerUbatchToken = 1ULL << 20;

int PlanMoeCpuLayers(const std::string &gguf_path, int n_ctx, int n_ubatch, int configured_cpu_layers,
                     int configured_safety_mib, bool mtp_enabled = false, int mtp_n_max = 0)
{
    const llama_speculative::GgufMoeLayout layout = llama_speculative::ReadGgufMoeLayout(gguf_path, mtp_enabled);
    if (layout.ok && layout.expert_count == 0)
    {
        return -1;
    }
    if (!layout.ok)
    {
        if (configured_cpu_layers >= 0)
        {
            My_Log{My_Log::Level::kWarning}
                << "[MoePlacement] GGUF tensor table unreadable, using llama.moe.cpu_layers="
                << configured_cpu_layers << " as configured" << std::endl;
            return configured_cpu_layers;
        }
        My_Log{My_Log::Level::kWarning}
            << "[MoePlacement] GGUF tensor table unreadable, placement left to llama.cpp defaults" << std::endl;
        return -1;
    }

    llama_moe::Inputs in;
    in.n_layers = layout.block_count;
    in.expert_count = layout.expert_count;
    in.expert_bytes_per_layer = layout.expert_bytes_per_layer;
    in.other_weight_bytes = layout.other_weight_bytes;
    in.kv_bytes = llama_speculative::EstimateAttentionKvBytes(gguf_path, static_cast<uint64_t>(n_ctx));
    in.rs_bytes = kMoeRecurrentStateBytes;
    in.compute_bytes = kMoeComputeBytesPerUbatchToken * static_cast<uint64_t>(std::max(n_ubatch, 1));
    if (mtp_enabled)
    {
        llama_moe::ApplyMtpLedgerTerms(in, mtp_n_max);
        My_Log{My_Log::Level::kWarning}
            << "[MoePlacement] mtp=1 n_max=" << mtp_n_max << " -> rs x" << (1 + std::max(mtp_n_max, 0))
            << ", kv +1/" << llama_moe::kMtpKvFractionDivisor << ", compute +1/"
            << llama_moe::kMtpComputeFractionDivisor << std::endl;
    }
    in.gpu_budget_bytes = llama_speculative::GetGpuFreeBytes();
    if (configured_safety_mib >= 0)
    {
        in.safety_bytes = static_cast<uint64_t>(configured_safety_mib) << 20;
    }
    in.explicit_cpu_layers = configured_cpu_layers;

    if (in.kv_bytes == 0 && configured_cpu_layers < 0)
    {
        My_Log{My_Log::Level::kWarning}
            << "[MoePlacement] KV estimate unavailable, placement left to llama.cpp defaults" << std::endl;
        return -1;
    }

    const llama_moe::Result result = llama_moe::PlanCpuMoe(in);
    if (layout.unloaded_blocks > 0)
    {
        My_Log{My_Log::Level::kWarning}
            << "[MoePlacement] nextn_predict_layers=" << layout.nextn_layers << " mtp=" << (mtp_enabled ? 1 : 0)
            << " -> " << layout.unloaded_blocks << " trailing block(s) not loaded, planning "
            << layout.block_count << " blocks" << std::endl;
    }
    My_Log{My_Log::Level::kWarning} << llama_moe::DescribeLedger(in, result) << std::endl;
    return result.ok ? result.n_cpu_moe : -1;
}
}

static void ApplyConfiguredMemoryLimit(double limit_gib)
{
    const llama_mem::WorkingSetLimitResult result = llama_mem::ApplyWorkingSetLimit(limit_gib);
    for (const auto &warning: result.warnings)
    {
        My_Log{My_Log::Level::kWarning} << "[Mem] ws_limit warning: " << warning << std::endl;
    }
    std::ostringstream extra;
    extra << "applied=" << (result.applied ? 1 : 0) << " requested_max=" << (result.max_bytes >> 20)
          << "MiB requested_min=" << (result.min_bytes >> 20) << "MiB effective_max="
          << (result.effective_max_bytes >> 20) << "MiB effective_min=" << (result.effective_min_bytes >> 20)
          << "MiB hard_max=" << (result.hard_max_enabled ? 1 : 0) << " error=" << result.error;
    My_Log{My_Log::Level::kInfo} << llama_mem::FormatReport("ws_limit", extra.str()) << "\n";
}

LLAMACppBuilder::LLAMACppBuilder(const ModelInstanceConfig &config) :
        ContextBase{config}
{
    std::string gguf_path;
    for (const auto &entry: fs::directory_iterator(model_config_.get_model_path()))
    {
        if (entry.is_regular_file() && entry.path().extension() == ".gguf")
        {
            gguf_path = entry.path().string();
        }
    }

    llama_speculative::DraftModelConfig draft_config;
    int configured_n_batch = 0;
    int configured_n_ubatch = 0;
    std::vector<std::string> configured_extra_args;
    bool configured_repack = false;
    double configured_memory_limit_gib = 0.0;
    bool configured_trim_embd_pages = false;
    int configured_moe_cpu_layers = -1;
    int configured_moe_safety_mib = -1;
    std::string configured_moe_placement;
    try
    {
        const std::string &config_path = model_config_.i_model_config_.get_config_path();
        if (!config_path.empty() && File::IsFileExist(config_path) && !File::IsFileEmpty(config_path))
        {
            std::ifstream config_stream(config_path);
            json model_json;
            config_stream >> model_json;
            draft_config = llama_speculative::DraftModelConfig::ParseFrom(model_json);
            if (model_json.is_object() && model_json.contains("llama") && model_json["llama"].is_object())
            {
                const json &llama_block = model_json["llama"];
                if (llama_block.contains("n_batch") && llama_block["n_batch"].is_number_integer())
                {
                    configured_n_batch = llama_block["n_batch"].get<int>();
                }
                if (llama_block.contains("n_ubatch") && llama_block["n_ubatch"].is_number_integer())
                {
                    configured_n_ubatch = llama_block["n_ubatch"].get<int>();
                }
                if (llama_block.contains("moe") && llama_block["moe"].is_object())
                {
                    const json &moe_block = llama_block["moe"];
                    if (moe_block.contains("cpu_layers") && moe_block["cpu_layers"].is_number_integer())
                    {
                        configured_moe_cpu_layers = moe_block["cpu_layers"].get<int>();
                    }
                    if (moe_block.contains("safety_mib") && moe_block["safety_mib"].is_number_integer())
                    {
                        configured_moe_safety_mib = moe_block["safety_mib"].get<int>();
                    }
                    if (moe_block.contains("placement") && moe_block["placement"].is_string())
                    {
                        configured_moe_placement = moe_block["placement"].get<std::string>();
                    }
                }
                if (llama_block.contains("repack") && llama_block["repack"].is_boolean())
                {
                    configured_repack = llama_block["repack"].get<bool>();
                }
                if (llama_block.contains("memory_limit_gib") && llama_block["memory_limit_gib"].is_number())
                {
                    configured_memory_limit_gib = llama_block["memory_limit_gib"].get<double>();
                }
                if (llama_block.contains("trim_embd_pages") && llama_block["trim_embd_pages"].is_boolean())
                {
                    configured_trim_embd_pages = llama_block["trim_embd_pages"].get<bool>();
                }
                if (llama_block.contains("extra_args") && llama_block["extra_args"].is_array())
                {
                    for (const auto &arg: llama_block["extra_args"])
                    {
                        if (arg.is_string())
                        {
                            configured_extra_args.push_back(arg.get<std::string>());
                        }
                    }
                }
            }
        }
    }
    catch (...)
    {
        My_Log{My_Log::Level::kDebug}
            << "[LLAMACpp] Failed to read optional draft_model field from model config.json, ignored\n";
    }
    const llama_spec::SpecMode spec_mode = draft_config.mode();
    bool speculative_requested = spec_mode.draft_file;
    bool draft_free_requested = spec_mode.draft_free;

    PrepareHexagonEnvironment();

#if defined(_WIN32)
    if ((speculative_requested || draft_free_requested) &&
        draft_config.spec_type.find("dflash") != std::string::npos &&
        std::getenv("GGML_KLEIDIAI_CHUNK_MULTIPLIER") == nullptr)
    {
        _putenv_s("GGML_KLEIDIAI_CHUNK_MULTIPLIER", "32");
        My_Log{} << "[Env] GGML_KLEIDIAI_CHUNK_MULTIPLIER=32 set\n";
    }
#endif

    size_t configured_context_size = model_config_.get_context_size();
    int n_ctx = configured_context_size > 0 ? static_cast<int>(configured_context_size) : 8192;

    std::string device = model_config_.get_device();
    std::transform(device.begin(), device.end(), device.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });

    std::vector<std::string> configured_devices = model_config_.get_devices_effective();
    if (configured_devices.empty())
    {
        configured_devices = {device == "cpu" ? "cpu" : (device == "npu" ? "npu" : "gpu")};
    }
    const auto configured_has = [&configured_devices](const char *name)
    {
        return std::find(configured_devices.begin(), configured_devices.end(), name) != configured_devices.end();
    };
    bool want_npu = configured_has("npu");
    bool want_gpu = configured_has("gpu");
    const bool want_cpu_share = configured_has("cpu");
    if (want_npu && !LlamaCppHasHtpDevice())
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACppBuilder] npu requested (device=" << device
            << ") but HTP0 is not registered; falling back to GPUOpenCL" << std::endl;
        want_npu = false;
        want_gpu = true;
    }
    if (!want_npu && !want_gpu)
    {
        device = "cpu";
    }
    bool htp_draft_dropped = false;
    if (speculative_requested && want_npu)
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACppBuilder] speculative decoding is disabled on HTP0 (the DSP aborts the draft warm-up decode with "
               "dspqueue_read 0x2e); loading the main model without the draft model on "
            << (want_gpu ? "HTP0+GPUOpenCL" : "HTP0") << std::endl;
        speculative_requested = false;
        htp_draft_dropped = true;
    }
    const char *ngram_npu_env = std::getenv("GENIE_NGRAM_NPU");
    const bool pure_ngram_spec = draft_config.spec_type.rfind("ngram", 0) == 0 &&
                                 draft_config.spec_type.find("mtp") == std::string::npos &&
                                 draft_config.spec_type.find("dflash") == std::string::npos &&
                                 draft_config.spec_type.find("eagle") == std::string::npos;
    const bool ngram_npu_allowed = draft_free_requested && want_npu && pure_ngram_spec &&
                                   ngram_npu_env != nullptr && std::atoi(ngram_npu_env) != 0;
    if (ngram_npu_allowed)
    {
        My_Log{} << "[LLAMACppBuilder] pure ngram speculation enabled on HTP0" << std::endl;
    }
    if (draft_free_requested && want_npu && !ngram_npu_allowed)
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACppBuilder] speculative decoding without a draft file is not enabled on HTP0; "
               "loading the main model without it" << std::endl;
        draft_free_requested = false;
    }
    if ((speculative_requested || draft_free_requested) && ExtraArgsSelectHtp(configured_extra_args))
    {
        ApplyHtpSpeculativeEnvDefaults();
    }
    std::vector<std::string> accelerators;
    for (const auto &name: configured_devices)
    {
        if ((name == "npu" && want_npu) || (name == "gpu" && want_gpu))
        {
            accelerators.emplace_back(name == "npu" ? "HTP0" : "GPUOpenCL");
        }
    }
    if (want_gpu && std::find(accelerators.begin(), accelerators.end(), "GPUOpenCL") == accelerators.end())
    {
        accelerators.emplace_back("GPUOpenCL");
    }
    std::string accelerator_list;
    for (const auto &name: accelerators)
    {
        accelerator_list += (accelerator_list.empty() ? "" : ",") + name;
    }
    {
        std::string devices_text;
        for (const auto &d: configured_devices)
        {
            devices_text += (devices_text.empty() ? "" : "+") + d;
        }
        My_Log{} << "[LLAMACppBuilder] device=" << device << ", devices_effective="
                 << (devices_text.empty() ? "(legacy)" : devices_text) << ", accelerators="
                 << (accelerator_list.empty() ? "none(cpu)" : accelerator_list) << "\n";
    }

    const llama_runtime::RuntimePlan *plan =
        (speculative_requested && model_config_.has_runtime_plan()) ? &model_config_.runtime_plan()
                                                                    : nullptr;
    if (plan)
    {
        if (plan->ctx_effective > 0 && static_cast<int>(plan->ctx_effective) != n_ctx &&
            !ExtraArgsSelectHtp(configured_extra_args))
        {
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACppBuilder] context_size clamped by planner: " << n_ctx << " -> "
                << plan->ctx_effective << std::endl;
            n_ctx = static_cast<int>(plan->ctx_effective);
        }
        My_Log{My_Log::Level::kWarning} << "[LLAMACppBuilder] [Planner] " << plan->rationale
                                        << std::endl;
    }

    auto parse_flash_attn = [](const std::string &value, llama_flash_attn_type fallback) {
        if (value == "on")
        {
            return LLAMA_FLASH_ATTN_TYPE_ENABLED;
        }
        if (value == "off")
        {
            return LLAMA_FLASH_ATTN_TYPE_DISABLED;
        }
        return fallback;
    };
    const llama_flash_attn_type draft_flash_attn =
            plan ? (llama_runtime::FlashAttnEnabled(plan->fa_draft) ? LLAMA_FLASH_ATTN_TYPE_ENABLED
                                                                    : LLAMA_FLASH_ATTN_TYPE_DISABLED)
                 : parse_flash_attn(draft_config.draft_flash_attn, LLAMA_FLASH_ATTN_TYPE_AUTO);

    std::vector<std::string> arg_strings = {
        "GenieService.exe",
        "--model", gguf_path,
        "--ctx-size", std::to_string(n_ctx),
        "--no-warmup",
        "-s", "42",
    };
    bool target_fa_on = false;
    if (plan)
    {
        target_fa_on = llama_runtime::FlashAttnEnabled(plan->fa_target);
        arg_strings.insert(arg_strings.end(),
                           {"-fa", target_fa_on ? "on" : "off"});
    }
    else if (!draft_config.flash_attn.empty())
    {
        target_fa_on = (draft_config.flash_attn == "on");
        arg_strings.insert(arg_strings.end(), {"-fa", draft_config.flash_attn});
    }

    if (target_fa_on && (speculative_requested || draft_free_requested) &&
        draft_config.spec_type.find("dflash") != std::string::npos &&
        !ExtraArgsUseQ8Kv(configured_extra_args))
    {
        if (std::getenv("GGML_OPENCL_FA_KQ_INT8") == nullptr)
        {
#if defined(_WIN32)
            _putenv_s("GGML_OPENCL_FA_KQ_INT8", "0");
#else
            setenv("GGML_OPENCL_FA_KQ_INT8", "0", 1);
#endif
            My_Log{} << "[Env] GGML_OPENCL_FA_KQ_INT8=0 set\n";
        }
    }
    if (!speculative_requested)
    {
        arg_strings.insert(arg_strings.end(), {"--fit", "off"});

        if (!draft_free_requested)
        {
            arg_strings.push_back("-no-cnv");
        }
    }
    if (speculative_requested)
    {
        fs::path draft_path = fs::path(model_config_.get_model_path()) / draft_config.path;
        arg_strings.insert(arg_strings.end(), {"-md", draft_path.string()});

        std::string spec_type = draft_config.spec_type;
        if (draft_config.ngram_mod && !spec_type.empty() &&
            spec_type.find("ngram-mod") == std::string::npos)
        {
            spec_type += ",ngram-mod";
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACppBuilder] ngram-mod appended to spec_type: " << spec_type << std::endl;
        }
        if (!spec_type.empty())
        {
            arg_strings.insert(arg_strings.end(), {"--spec-type", spec_type});
        }
        if (draft_config.spec_draft_n_max > 0)
        {
            arg_strings.insert(arg_strings.end(),
                                {"--spec-draft-n-max", std::to_string(draft_config.spec_draft_n_max)});
        }
        arg_strings.insert(arg_strings.end(),
                            {"--spec-draft-p-min", std::to_string(draft_config.spec_draft_p_min)});
        const int draft_n_gpu_layers = model_config_.is_speculative_draft_forced_cpu()
                                           ? 0
                                           : draft_config.n_gpu_layers;
        if (device == "cpu")
        {
            arg_strings.insert(arg_strings.end(), {"-ngld", "0"});
        }
        else if (draft_n_gpu_layers >= 0)
        {
            arg_strings.insert(arg_strings.end(), {"-ngld", std::to_string(draft_n_gpu_layers)});
        }
        int fit_target_mib = draft_config.fit_target_mib;

        if (plan && fit_target_mib < 0)
        {
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACppBuilder] -fitt omitted: no-op on both paths (built-in -ot aborts "
                   "common_fit_params; explicit -ngl makes fit.cpp give up)" << std::endl;
        }
        else if (fit_target_mib < 0 && device != "cpu" && draft_n_gpu_layers != 0)
        {
            std::error_code size_ec;
            const auto draft_bytes = fs::file_size(draft_path, size_ec);
            if (!size_ec && draft_bytes > 0)
            {
                constexpr uint64_t kBytesPerMib = 1ULL << 20;
                constexpr int kLlamaFitTargetDefaultMib = 1024;
                const int draft_weight_mib =
                    static_cast<int>((draft_bytes + kBytesPerMib - 1) / kBytesPerMib);
                fit_target_mib = kLlamaFitTargetDefaultMib + draft_weight_mib;
                My_Log{My_Log::Level::kWarning}
                    << "[LLAMACppBuilder] -fitt auto: " << kLlamaFitTargetDefaultMib << " + draft weights "
                    << draft_weight_mib << " MiB = " << fit_target_mib << std::endl;
            }
        }
        if (fit_target_mib >= 0)
        {
            arg_strings.insert(arg_strings.end(), {"-fitt", std::to_string(fit_target_mib)});
        }
        if (!draft_config.target_samplers.empty())
        {
            arg_strings.insert(arg_strings.end(), {"--samplers", draft_config.target_samplers});
        }
        if (draft_config.target_temp >= 0.0f)
        {
            arg_strings.insert(arg_strings.end(), {"--temp", std::to_string(draft_config.target_temp)});
        }
        if (draft_config.target_top_k >= 0)
        {
            arg_strings.insert(arg_strings.end(), {"--top-k", std::to_string(draft_config.target_top_k)});
        }
        if (draft_config.target_top_p >= 0.0f)
        {
            arg_strings.insert(arg_strings.end(), {"--top-p", std::to_string(draft_config.target_top_p)});
        }
        if (draft_config.ngram_mod_n_min >= 0)
        {
            arg_strings.insert(arg_strings.end(),
                                {"--spec-ngram-mod-n-min", std::to_string(draft_config.ngram_mod_n_min)});
        }
        if (draft_config.ngram_mod_n_match >= 0)
        {
            arg_strings.insert(arg_strings.end(),
                                {"--spec-ngram-mod-n-match", std::to_string(draft_config.ngram_mod_n_match)});
        }
    }
    else if (draft_free_requested)
    {
        const std::vector<std::string> spec_args = llama_spec::BuildDraftFreeArgs(
            draft_config.spec_type, draft_config.spec_draft_n_max, draft_config.spec_draft_p_min,
            draft_config.ngram_mod_n_min, draft_config.ngram_mod_n_match);
        arg_strings.insert(arg_strings.end(), spec_args.begin(), spec_args.end());
    }

    constexpr int kDefaultBatch = 2048;
    constexpr int kDefaultUbatch = 512;

    int n_batch = configured_n_batch > 0 ? configured_n_batch
                  : (plan ? static_cast<int>(plan->n_batch) : kDefaultBatch);
    int n_ubatch = configured_n_ubatch > 0 ? configured_n_ubatch
                   : (plan ? static_cast<int>(plan->n_ubatch) : kDefaultUbatch);
    if (configured_n_batch < 0 || configured_n_ubatch < 0)
    {
        My_Log{My_Log::Level::kWarning} << "[LLAMACppBuilder] llama.n_batch=" << configured_n_batch
                                      << " / llama.n_ubatch=" << configured_n_ubatch
                                      << " must be positive; negative values replaced by defaults "
                                      << kDefaultBatch << " / " << kDefaultUbatch << "." << std::endl;
    }
    if (n_batch > n_ctx)
    {
        My_Log{My_Log::Level::kWarning} << "[LLAMACppBuilder] n_batch=" << n_batch << " exceeds n_ctx=" << n_ctx
                                      << "; clamping n_batch to n_ctx." << std::endl;
        n_batch = n_ctx;
    }
    if (n_ubatch > n_batch)
    {
        My_Log{My_Log::Level::kWarning} << "[LLAMACppBuilder] n_ubatch=" << n_ubatch << " exceeds n_batch=" << n_batch
                                      << "; clamping n_ubatch to n_batch." << std::endl;
        n_ubatch = n_batch;
    }
    constexpr int kHtpLargeModelUbatch = 128;
    if (want_npu && configured_n_ubatch <= 0 && n_ubatch > kHtpLargeModelUbatch)
    {
        const uint64_t htp_budget = llama_speculative::GetTotalPhysicalMemoryBytes() / 2;
        const uint64_t htp_need =
            want_gpu ? 0 : llama_speculative::EstimateHtpMappedBytes(gguf_path, static_cast<uint64_t>(n_ctx));
        if (htp_draft_dropped || want_gpu || htp_need > htp_budget)
        {
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACppBuilder] HTP0 n_ubatch " << n_ubatch << " -> " << kHtpLargeModelUbatch
                << " (draft dropped on HTP0: " << (htp_draft_dropped ? 1 : 0) << ", mapped estimate "
                << (htp_need >> 20) << " MiB, budget " << (htp_budget >> 20) << " MiB = half of physical memory)"
                << std::endl;
            n_ubatch = kHtpLargeModelUbatch;
        }
    }
    if (model_config_.is_speculative_reduced_ubatch() && n_ubatch > 1)
    {
        const int reduced = n_ubatch / 2;
        My_Log{My_Log::Level::kWarning} << "[LLAMACppBuilder] reduced ubatch requested: n_ubatch " << n_ubatch
                                      << " -> " << reduced << std::endl;
        n_ubatch = reduced;
    }
    arg_strings.insert(arg_strings.end(), {"-b", std::to_string(n_batch), "-ub", std::to_string(n_ubatch)});
    My_Log{My_Log::Level::kInfo} << "[LLAMACppBuilder] n_batch=" << n_batch << ", n_ubatch=" << n_ubatch
                                  << (configured_n_batch > 0 || configured_n_ubatch > 0 ? " (from config llama block)" : " (defaults)")
                                  << std::endl;
    int moe_n_cpu_moe = -1;
    int moe_whole_layer_ngl = -1;
    if (device != "cpu" && !want_npu && !speculative_requested && accelerators.size() == 1 &&
        !llama_moe::UserOverridesPlacement(configured_extra_args))
    {
        moe_n_cpu_moe = PlanMoeCpuLayers(gguf_path, n_ctx, n_ubatch, configured_moe_cpu_layers,
                                         configured_moe_safety_mib, draft_free_requested && spec_mode.mtp,
                                         llama_spec::DraftFreeNMax(draft_config.spec_draft_n_max));
        if (llama_moe::IsWholeLayerMode(configured_moe_placement))
        {
            const uint32_t file_blocks = llama_speculative::ReadGgufBlockCount(gguf_path);
            moe_whole_layer_ngl = llama_moe::WholeLayerGpuLayers(file_blocks, moe_n_cpu_moe);
            My_Log{My_Log::Level::kWarning}
                << "[MoePlacement] placement=layers n_cpu_moe=" << moe_n_cpu_moe << " file_blocks=" << file_blocks
                << (moe_whole_layer_ngl > 0
                        ? " -> whole layers on CPU: -ngl " + std::to_string(moe_whole_layer_ngl) +
                              ", CPU extra buffer types (repack/KleidiAI) enabled"
                        : std::string(" -> nothing to move off the GPU, placement unchanged"))
                << std::endl;
        }
    }
    if (device == "cpu")
    {

        arg_strings.insert(arg_strings.end(), {"-ngl", "0"});
    }
    else if (!speculative_requested)
    {
        int n_gpu_layers = 99;
        std::string tensor_split;
        if (accelerators.size() > 1 || (want_cpu_share && moe_n_cpu_moe <= 0))
        {
            std::vector<uint64_t> budgets;
            for (const auto &name: accelerators)
            {
                budgets.push_back(llama_placement::WithMargin(
                    name == "HTP0" ? llama_speculative::GetHtpBudgetBytes() : llama_speculative::GetGpuFreeBytes()));
            }
            const uint64_t need = llama_speculative::EstimateHtpMappedBytes(gguf_path, static_cast<uint64_t>(n_ctx));
            const uint32_t n_layers = llama_speculative::ReadGgufBlockCount(gguf_path);
            const bool budgets_known = need > 0 && n_layers > 0 &&
                                       std::all_of(budgets.begin(), budgets.end(),
                                                   [](uint64_t budget) { return budget > 0; });
            if (budgets_known)
            {
                const llama_placement::Split split =
                    llama_placement::ComputeSplit(budgets, need, n_layers, want_cpu_share);
                n_gpu_layers = split.n_gpu_layers;
                if (accelerators.size() > 1)
                {
                    for (const uint64_t share: split.shares)
                    {
                        tensor_split += (tensor_split.empty() ? "" : ",") +
                                        std::to_string(std::max<uint64_t>(1, share >> 20));
                    }
                }
                My_Log{My_Log::Level::kWarning}
                    << "[LLAMACppBuilder] placement split: devices=" << accelerator_list
                    << (want_cpu_share ? "+cpu" : "") << ", need_mib=" << (need >> 20)
                    << ", ngl=" << n_gpu_layers << ", ts=" << (tensor_split.empty() ? "(default)" : tensor_split)
                    << std::endl;
            }
            else
            {
                if (want_cpu_share && n_layers > 0)
                {
                    n_gpu_layers = std::max<int>(1, static_cast<int>(n_layers * 9 / 10));
                }
                My_Log{My_Log::Level::kWarning}
                    << "[LLAMACppBuilder] device budgets unknown, using llama.cpp default split (ngl="
                    << n_gpu_layers << ")" << std::endl;
            }
        }
        if (moe_whole_layer_ngl > 0)
        {
            n_gpu_layers = moe_whole_layer_ngl;
        }
        arg_strings.insert(arg_strings.end(), {"--device", accelerator_list, "-ngl", std::to_string(n_gpu_layers)});
        if (!tensor_split.empty())
        {
            arg_strings.insert(arg_strings.end(), {"-ts", tensor_split});
        }
        arg_strings.insert(arg_strings.end(), {"--load-mode", "none"});
        if (moe_whole_layer_ngl <= 0 && !configured_repack)
        {
            arg_strings.emplace_back("--no-repack");
        }
        arg_strings.emplace_back("--no-host");
    }
    else if (LlamaCppHasHtpDevice())
    {
        arg_strings.insert(arg_strings.end(), {"--device", "GPUOpenCL", "-devd", "GPUOpenCL"});
    }
    if (device != "cpu" && !want_npu)
    {
        const bool user_ot = std::any_of(configured_extra_args.begin(), configured_extra_args.end(),
                                         [](const std::string &a) { return a == "-ot" || a == "--override-tensor"; });
        if (speculative_requested && model_config_.is_speculative_full_gpu())
        {
            arg_strings.insert(arg_strings.end(), {"-ngl", "99"});
        }
        else if (speculative_requested && !user_ot && draft_config.spec_type.find("dflash") != std::string::npos)
        {

            const uint32_t block_count = llama_speculative::ReadGgufBlockCount(gguf_path);
            const uint32_t cpu_layers = draft_config.ffn_cpu_layers >= 0
                                            ? static_cast<uint32_t>(draft_config.ffn_cpu_layers)
                                            : (plan ? plan->ffn_cpu_layers
                                                    : llama_speculative::kDflashFfnCpuLayersDefault);
            const std::string ot = llama_speculative::BuildDflashFfnCpuOverride(block_count, cpu_layers);
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACppBuilder] ffn cpu layers: " << cpu_layers
                << (draft_config.ffn_cpu_layers >= 0 ? " (from config)" : " (default)")
                << ", blocks=" << block_count << std::endl;
            if (!ot.empty())
            {
                arg_strings.insert(arg_strings.end(), {"-ot", ot});
            }
        }
    }
    if (moe_n_cpu_moe > 0 && moe_whole_layer_ngl <= 0)
    {
        arg_strings.insert(arg_strings.end(), {"--n-cpu-moe", std::to_string(moe_n_cpu_moe)});
    }
    arg_strings.insert(arg_strings.end(), configured_extra_args.begin(), configured_extra_args.end());

    {
        std::string argv_dump;
        for (const auto &s: arg_strings)
        {
            argv_dump += s + " ";
        }
        My_Log{} << "[LLAMACpp] ARGV: " << argv_dump << "\n";
    }

    std::vector<char *> argv;
    argv.reserve(arg_strings.size());
    for (auto &s: arg_strings)
    {
        argv.push_back(s.data());
    }

    common_params params;
    const enum llama_example example =
        (speculative_requested || draft_free_requested) ? LLAMA_EXAMPLE_SERVER : LLAMA_EXAMPLE_COMPLETION;
    if (!common_params_parse((int) argv.size(), argv.data(), params, example, nullptr))
    {
        throw std::runtime_error("common param parse failed");
    }

    params.verbosity = 0;

    if (params.n_parallel < 0)
    {
        params.n_parallel = 1;
        params.kv_unified = true;
    }

    const bool skip_thread_override = plan && plan->full_gpu && draft_config.n_threads <= 0 &&
                                      draft_config.n_threads_batch <= 0;
    if (skip_thread_override)
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACppBuilder] -t/-tb not set: full GPU placement, no resident CPU weights"
            << std::endl;
    }
    else
    {
        const auto hw_threads = static_cast<int32_t>(std::thread::hardware_concurrency());
        const int32_t usable_threads = hw_threads > 0 ? hw_threads : 4;
        const bool draft_threads = speculative_requested && draft_config.n_threads > 0;
        const bool draft_threads_batch = speculative_requested && draft_config.n_threads_batch > 0;
        const bool set_threads = !ExtraArgsHasFlag(configured_extra_args, "-t", "--threads");
        const bool set_threads_batch = !ExtraArgsHasFlag(configured_extra_args, "-tb", "--threads-batch");
#if defined(_WIN32)
        const bool set_affinity = !ExtraArgsHasAffinityFlag(configured_extra_args);
#else
        const bool set_affinity = false;
#endif
        const bool qwen4exp_htp = ((set_threads && !draft_threads) || (set_threads_batch && !draft_threads_batch) ||
                                   set_affinity) &&
                                  IsQwen4expOnHtp(configured_extra_args, configured_devices, gguf_path);
        const bool arch_threads = qwen4exp_htp && set_threads && !draft_threads;
        const bool arch_threads_batch = qwen4exp_htp && set_threads_batch && !draft_threads_batch;
        if (set_threads)
        {
            params.cpuparams.n_threads = usable_threads;
            if (draft_threads)
            {
                params.cpuparams.n_threads = draft_config.n_threads;
            }
            else if (arch_threads)
            {
                params.cpuparams.n_threads = std::min(kQwen4expHtpThreads, usable_threads);
            }
        }
        if (set_threads_batch)
        {
            params.cpuparams_batch.n_threads = params.cpuparams.n_threads;
            if (draft_threads_batch)
            {
                params.cpuparams_batch.n_threads = draft_config.n_threads_batch;
            }
            else if (arch_threads_batch)
            {
                params.cpuparams_batch.n_threads = std::min(kQwen4expHtpThreadsBatch, usable_threads);
            }
        }
        if (arch_threads || arch_threads_batch)
        {
            My_Log{} << "[Threads] n_threads=" << params.cpuparams.n_threads
                     << " n_threads_batch=" << params.cpuparams_batch.n_threads << " (qwen4exp default"
                     << (arch_threads && arch_threads_batch ? ""
                                                            : (arch_threads ? ", n_threads only"
                                                                            : ", n_threads_batch only"))
                     << ")\n";
        }
#if defined(_WIN32)
        if (qwen4exp_htp && set_affinity)
        {
            ApplyDecodeAffinity(params);
        }
#endif
    }

    params.n_predict = -1;

    params.n_outputs_max = std::max<int32_t>(
        16, (speculative_requested || draft_free_requested) ? std::max(1, params.speculative.draft.n_max) + 1 : 1);

    params.special = true;

    if (speculative_requested)
    {
        My_Log{} << "[LLAMACpp] Speculative decoding requested: draft_path="
                 << params.speculative.draft.mparams.path
                 << ", spec_type=" << draft_config.spec_type
                 << ", n_max=" << params.speculative.draft.n_max
                 << ", p_min=" << params.speculative.draft.p_min
                 << ", n_gpu_layers=" << params.speculative.draft.n_gpu_layers
                 << ", required=" << draft_config.required << "\n";
    }
    else if (draft_free_requested)
    {
        My_Log{} << "[LLAMACpp] Speculative decoding requested without a draft file: spec_type="
                 << draft_config.spec_type
                 << ", n_max=" << params.speculative.draft.n_max
                 << ", p_min=" << params.speculative.draft.p_min << "\n";
    }

    My_Log{} << "[LLAMACpp] Loaded params: device=" << device
             << ", accelerators=" << (accelerator_list.empty() ? "none(cpu)" : accelerator_list)
             << ", n_ctx=" << params.n_ctx
             << ", n_gpu_layers=" << params.n_gpu_layers
             << ", no_extra_bufts=" << params.no_extra_bufts
             << ", no_host=" << params.no_host
             << ", n_batch=" << params.n_batch
             << ", n_ubatch=" << params.n_ubatch
             << ", n_threads=" << params.cpuparams.n_threads
             << ", n_parallel=" << params.n_parallel
             << ", kv_unified=" << params.kv_unified
             << "\n";

    impl_ = new Impl{std::move(params), draft_flash_attn};

    My_Log{My_Log::Level::kInfo}
        << llama_mem::FormatReport("load_done", "bufs=" + llama_mem::DescribeDeviceBuffers()) << "\n";
    if (configured_memory_limit_gib > 0.0)
    {
        ApplyConfiguredMemoryLimit(configured_memory_limit_gib);
    }
    if (configured_trim_embd_pages)
    {
        impl_->EnableEmbdTrim(gguf_path);
    }
}

int LLAMACppBuilder::SetParams(const std::string &key, const std::string &value)
{
    if (impl_ && key == "size")
    {
        impl_->max_length_ = std::stoi(value);
        My_Log{My_Log::Level::kInfo}
            << "[LLAMACpp] SetParams: max_length=" << impl_->max_length_ << std::endl;
    }
    return 0;
}

bool LLAMACppBuilder::Query(const ModelInput &model_input, const Callback& callback,
                             PrefillHeartbeatCallback prefill_heartbeat)
{

    auto t_lock_wait_start = std::chrono::steady_clock::now();
    QueryScope query_scope{*this};
    if (!query_scope.admitted())
    {
        return false;
    }
    std::lock_guard<std::mutex> lock(query_mutex_);
    int64_t lock_wait_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t_lock_wait_start).count();
    if (lock_wait_ms > 10)
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACpp] query_mutex_ wait time: " << lock_wait_ms << "ms (lock contention detected)\n";
    }
    if (query_scope.stopped())
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACpp] Query cancelled: Stop() was issued while it was waiting for query_mutex_\n";
        return false;
    }
    if (prefill_heartbeat && !prefill_heartbeat())
        return false;

    struct DoneGuard
    {
        Impl *impl;

        ~DoneGuard()
        {
            {
                std::lock_guard<std::mutex> lk(impl->m);
                impl->done = true;
            }
            impl->cv.notify_all();
        }
    } done_guard{impl_};

    auto &prompt = model_input.text_;

    const char *query_type_label;
    bool is_aux_inference;
    if (prompt.find("You are a security classifier") != std::string::npos)
    {
        query_type_label = "SECURITY_CHECK";
        is_aux_inference = true;
    }
    else if (prompt.find("You are a task complexity classifier") != std::string::npos)
    {
        query_type_label = "COMPLEXITY_CHECK";
        is_aux_inference = true;
    }
    else if (prompt.find("You are a redaction assistant") != std::string::npos)
    {
        query_type_label = "DESENSITIZE";
        is_aux_inference = true;
    }
    else if (prompt.find("You are a compression assistant") != std::string::npos)
    {
        query_type_label = "SUMMARIZATION";
        is_aux_inference = true;
    }

    else if (model_input.agent_type_ == "main")
    {
        query_type_label = "MAINAGENT_INFERENCE";
        is_aux_inference = false;
    }
    else
    {
        query_type_label = "SUBAGENT_INFERENCE";
        is_aux_inference = false;
    }

    if (!is_aux_inference)
    {
        My_Log{} << "\n[Prompt] [" << query_type_label << "][" << model_config_.get_model_name() << "]:\n"
                 << prompt << "\n------------\n\n"
                 << "[Response] [" << query_type_label << "][" << model_config_.get_model_name() << "]:\n";
    }
    else
    {
        My_Log{} << "\n[Prompt] [" << query_type_label << "]:\n"
                 << prompt << "\n------------\n\n"
                 << "[Response] [" << query_type_label << "]:\n";
    }

    std::string query_type_bracketed = std::string("[") + query_type_label + "]";
    impl_->think_time_budget_s_ = model_input.think_time_budget_s_;
    impl_->think_min_tokens_ = model_input.think_min_tokens_;
    impl_->think_max_tokens_ = model_input.think_max_tokens_;
    impl_->think_ctx_reserve_ = model_input.think_ctx_reserve_;
    impl_->think_force_min_floor_ = model_input.think_force_min_floor_;
    impl_->skip_checkpoint_save_ = model_input.skip_checkpoint_save_;
    impl_->prefix_ckpt_hint_bytes_ = model_input.prefix_ckpt_hint_bytes_;
    {
        std::lock_guard<std::mutex> cache_lock(token_length_mutex_);
        impl_->pretokenized_.clear();
        if (pretokenized_text_ == prompt)
        {
            impl_->pretokenized_.swap(pretokenized_);
            pretokenized_text_.clear();
        }
    }
    bool result = impl_->Query(prompt, callback, prefill_heartbeat,
                                query_type_bracketed.c_str(), is_aux_inference,
                                stop_epoch_, query_scope.epoch());
    stopped_by_output_limit_ = impl_->stopped_by_output_limit_;
    stopped_by_repeat_guard_ = impl_->stopped_by_repeat_guard_;
    return result;
}

LLAMACppBuilder::~LLAMACppBuilder()
{
    MarkDestroying();
    if (impl_)
    {
        std::unique_lock<std::mutex> lk(impl_->m);
        if (!impl_->cv.wait_for(lk, std::chrono::seconds(6), [this]
        { return impl_->done; }))
        {
            My_Log{My_Log::Level::kWarning}
                << "[LLAMACpp] ~LLAMACppBuilder(): query did not finish within 6s after stop request" << std::endl;
        }
    }
    WaitForIdle(8000);
    delete impl_;
    impl_ = nullptr;
}

void LLAMACppBuilder::SetPrefixCacheEnabled(bool enabled)
{
    g_llama_prefix_cache_enabled.store(enabled);
}

void LLAMACppBuilder::SetDegenerateRepeatGuardEnabled(bool enabled)
{
    g_degenerate_repeat_guard_enabled.store(enabled);
}

void LLAMACppBuilder::SetDegenerateRepeatGuardMaxPeriod(int max_period)
{
    g_degenerate_repeat_guard_max_period.store(max_period);
}

void LLAMACppBuilder::SetDegenerateRepeatGuardMinSpanBytes(int min_span_bytes)
{
    g_degenerate_repeat_guard_min_span_bytes.store(min_span_bytes);
}

void LLAMACppBuilder::SetPrefixHeadCheckpoints(int n, bool from_config)
{
    g_llama_prefix_head_checkpoints.store(n);
    if (from_config)
    {
        g_llama_prefix_head_checkpoints_explicit.store(true);
    }
}

bool LLAMACppBuilder::ApplyPlannedHeadCheckpoints(int n)
{

    if (g_llama_prefix_head_checkpoints_explicit.load())
    {
        return false;
    }
    g_llama_prefix_head_checkpoints.store(n);
    return true;
}

bool LLAMACppBuilder::UsesCrossRequestPrefixCache() const
{
    return g_llama_prefix_cache_enabled.load();
}

bool LLAMACppBuilder::SupportsAttnOnlyEvict() const
{
    if (!AttnOnlyEvictEnabled() || !g_llama_prefix_cache_enabled.load() || !impl_ || !impl_->llama_init)
    {
        return false;
    }
    llama_context *c = impl_->llama_init->context();
    return c && Impl::SupportsAttnOnlyEvictModel(c);
}

void LLAMACppBuilder::ClearConversationState()
{
    std::lock_guard<std::mutex> lock(query_mutex_);
    if (impl_)
    {
        impl_->ClearPrefixCache();
    }
}

json LLAMACppBuilder::GetLastQueryTraceMetrics() const
{
    return impl_ ? impl_->GetLastQueryTraceMetrics() : json(nullptr);
}

bool LLAMACppBuilder::Stop()
{
    StopScope stop_scope{*this};
    if (!stop_scope.admitted() || !impl_)
    {
        return true;
    }
    stop_epoch_.fetch_add(1);
    std::unique_lock<std::mutex> lk(impl_->m);
    if (!impl_->cv.wait_for(lk, std::chrono::seconds(6), [this]
    { return impl_->done; }))
    {
        My_Log{My_Log::Level::kWarning}
            << "[LLAMACpp] Stop(): query did not finish within 6s after stop request" << std::endl;
    }
    return true;
}

json LLAMACppBuilder::HandleProfile()
{
    json result;

    const json m = impl_ ? impl_->GetLastQueryTraceMetrics() : json(nullptr);
    if (m.is_object())
    {
        int64_t ttft_ms = m.value("ttft_ms", (int64_t) 0);
        result["time_to_first_token"] = FormatFixed2(ttft_ms > 0 ? ttft_ms / 1000.0 : 0.0);
        result["token_generation_time"] = FormatFixed2(m.value("decode_ms", (int64_t) 0) / 1000.0);
        result["prompt_processing_rate"] = FormatFixed2(m.value("prefill_tok_s", 0.0));
        result["token_generation_rate"] = FormatFixed2(m.value("decode_tok_s", 0.0));
        result["num_prompt_tokens"] = m.value("prompt_tokens", 0);
        result["num_prefill_tokens"] = m.value("prefill_tokens", 0);
        result["prefill_time"] = FormatFixed2(m.value("prefill_ms", (int64_t) 0) / 1000.0);
        result["num_generated_tokens"] = m.value("gen_tokens", 0);
        return result;
    }

    if (impl_)
    {
        std::unique_lock<std::mutex> query_lock(query_mutex_, std::try_to_lock);
        if (!query_lock.owns_lock())
        {
            return result;
        }
        llama_context *ctx = impl_->llama_init->context();
        if (!ctx)
        {
            return result;
        }

        llama_perf_context_data perf_ctx = llama_perf_context(ctx);

        result["time_to_first_token"] = FormatFixed2(perf_ctx.t_p_eval_ms / 1000.0);

        result["token_generation_time"] = FormatFixed2(perf_ctx.t_eval_ms / 1000.0);

        result["prompt_processing_rate"] = FormatFixed2(
                perf_ctx.t_p_eval_ms > 0 ? (perf_ctx.n_p_eval * 1000.0) / perf_ctx.t_p_eval_ms : 0.0);

        result["token_generation_rate"] = FormatFixed2(
                perf_ctx.t_eval_ms > 0 ? (perf_ctx.n_eval * 1000.0) / perf_ctx.t_eval_ms : 0.0);

        result["num_prompt_tokens"] = perf_ctx.n_p_eval;
        result["num_generated_tokens"] = perf_ctx.n_eval;
    }

    return result;
}

bool LLAMACppBuilder::CanSplitTokenLength(const std::string &head, const std::string &tail) const
{
    return impl_ != nullptr && impl_->split_boundary_.CanSplit(head, tail);
}

size_t LLAMACppBuilder::TokenLength(const std::string &text)
{
    {
        std::lock_guard<std::mutex> cache_lock(token_length_mutex_);
        const auto it = token_length_cache_.find(text);
        if (it != token_length_cache_.end())
        {
            return it->second;
        }
    }

    std::lock_guard<std::mutex> lock(query_mutex_);
    llama_context *ctx = impl_->llama_init->context();
    if (ctx == nullptr)
    {
        return 0;
    }

    auto tokens = common_tokenize(ctx, text, /* add_special = */ false, /* parse_special = */ true);

    constexpr size_t kCacheBudgetBytes = 8u << 20;
    const size_t entry_bytes = text.size() + 64;
    if (entry_bytes <= kCacheBudgetBytes)
    {
        std::lock_guard<std::mutex> cache_lock(token_length_mutex_);
        if (token_length_cache_bytes_ + entry_bytes > kCacheBudgetBytes)
        {
            token_length_cache_.clear();
            token_length_cache_bytes_ = 0;
        }
        if (token_length_cache_.emplace(text, tokens.size()).second)
        {
            token_length_cache_bytes_ += entry_bytes;
        }
    }
    const size_t token_count = tokens.size();
    constexpr size_t kReuseMinBytes = 4096;
    if (text.size() >= kReuseMinBytes)
    {
        std::lock_guard<std::mutex> cache_lock(token_length_mutex_);
        pretokenized_text_ = text;
        pretokenized_ = std::move(tokens);
    }
    return token_count;
}
