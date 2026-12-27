//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef LOG_H
#define LOG_H

#include <sstream>
#include <mutex>
#include <fstream>
#include <iomanip>
#include <filesystem>
#include <functional>
#include <chrono>
#include <ctime>
#include <condition_variable>
#include <cstdlib>
#include <cstring>
#include <thread>

#if defined(_WIN32) || defined(__WIN32__) || defined(WIN32) || (defined(__linux__) && !defined(__ANDROID__))

#define RED "\033[31m"
#define GREEN "\033[32m"
#define YELLOW "\033[33m"
#define BLUE "\033[34m"
#define MAGENTA "\033[35m"
#define CYAN "\033[36m"
#define BOLD "\033[1m"
#define UNDERLINE "\033[4m"
#define ITALIC "\033[3m"
#define RESET "\033[0m"

#endif

#ifdef __ANDROID__
#include <android/log.h>
#include <unistd.h>

#define RED ""
#define GREEN ""
#define YELLOW ""
#define BLUE ""
#define MAGENTA ""
#define CYAN ""
#define BOLD ""
#define UNDERLINE ""
#define ITALIC ""
#define RESET ""
#endif

class My_Log
{
public:
    enum Level
    {
        kAlways,
        kError,
        kWarning,
        kInfo,
        kDebug,
        kVerbose,
    };

    static void Init(Level lev, std::string &&log_path)
    {
        Level_ = (lev > Level::kVerbose || lev <= Level::kAlways) ? Level::kError : lev;
        if (log_path.empty())
        {
            func_ = &My_Log::LogConsole;
            return;
        }

        LoggerHelper::kFile_.log_path_ = std::move(log_path);
        bool opened = false;
        {
            std::lock_guard<std::mutex> lock(file_mtx_);
            LoggerHelper::kFile_.tmp_path_ =
                    std::filesystem::path{LoggerHelper::kFile_.log_path_}.parent_path().append("tmp.log").generic_string();
            LoggerHelper::kFile_.out_.close();
            LoggerHelper::kFile_.out_.open(LoggerHelper::kFile_.log_path_, std::ios::app | std::ios::binary);
            opened = LoggerHelper::kFile_.out_.is_open();
        }

        if (!opened)
        {
            func_ = &My_Log::LogConsole;
            My_Log{My_Log::Level::kAlways} << "create or open file failed:  " << errno << std::endl;
            return;
        }

        func_ = &My_Log::LogFile;
    }

    static void ShowStatus()
    {
        My_Log{My_Log::Level::kInfo} << "log level setting: " << Level_ << std::endl;
        if (!LoggerHelper::kFile_.log_path_.empty())
        {
            My_Log{My_Log::Level::kInfo} << "log path: " << LoggerHelper::kFile_.log_path_ << std::endl;
        }
        if (!LoggerHelper::kFile_.tmp_path_.empty())
        {
            My_Log{My_Log::Level::kInfo} << "tmp path: " << LoggerHelper::kFile_.tmp_path_ << std::endl;
        }
    }

    My_Log(char *msg, Level lev = kWarning) : My_Log{lev}
    {
        Log(msg, LoggerHelper::kConsoleBufferLen - 1);
    }

    My_Log(const std::string &msg, Level lev = kWarning) : My_Log{lev}
    {
        Log(msg.c_str(), msg.size());
    }

    explicit My_Log(Level lev = kWarning) : lev_{lev} {}

    template<typename T>
    My_Log &operator<<(const T &value)
    {
        if (lev_ <= Level_)
        {
            os_ << value;
        }
        return *this;
    }

    My_Log &operator<<(std::ostream &(*func)(std::ostream &))
    {
        func(os_);

        if (func == static_cast<std::ostream &(*)(std::ostream &)>(std::endl) ||
            func == static_cast<std::ostream &(*)(std::ostream &)>(std::flush))
        {
            const std::string text = os_.str();
            Log(text.c_str(), text.size());
            os_.str("");
        }
        return *this;
    }

    ~My_Log()
    {
        if (os_.tellp() != std::streampos{0})
        {
            const std::string text = os_.str();
            Log(text.c_str(), text.size());
        }
    }

    My_Log &set_tag(const char *const tag)
    {
        tag_ = const_cast<char *>(tag);
        return *this;
    }

    My_Log &original(bool output = true)
    {
        if (output)
        {
            get_log_title_ = []() { return ""; };
        }
        return *this;
    }

    My_Log &deferred_flush()
    {
#if defined(_WIN32) && !defined(GENIEAPI_EXPORTS)
        defer_flush_ = true;
#endif
        return *this;
    }

    static void FlushPending()
    {
        fflush(stdout);
        if (file_mtx_.try_lock())
        {
            if (LoggerHelper::kFile_.out_.is_open())
            {
                LoggerHelper::kFile_.out_.flush();
            }
            file_mtx_.unlock();
        }
    }

    static std::string GetTimeString()
    {
        auto now = std::chrono::system_clock::now();
        std::time_t t = std::chrono::system_clock::to_time_t(now);
        auto milliseconds = std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()) % 1000;
        std::tm tm{};
#if defined(_WIN32)
        localtime_s(&tm, &t);
#else
        localtime_r(&t, &tm);
#endif
        std::ostringstream oss;
        oss << std::put_time(&tm, "%Y-%m-%d %H:%M:%S");
        oss << '.' << std::setfill('0') << std::setw(3) << milliseconds.count();

        return oss.str();
    }

    static inline Level Level_{Level::kAlways};
private:
    class LoggerHelper
    {
    public:
        static inline struct Console
        {
            const uint16_t kConsoleBufferLen;
            const char *const kDefaultLogTag;

            constexpr Console() noexcept
                    : kConsoleBufferLen(1018),
                      kDefaultLogTag("genieapiservice_log") {}
        } kConsole_;

        static inline struct File
        {
            std::string log_path_;
            std::ofstream out_;
            const uint32_t kNewOffset_;
            const uint32_t kMaxSize_;
            std::string tmp_path_;

            File() noexcept
                    : kNewOffset_(4 * 1024 * 1024),
                      kMaxSize_{6 * 1024 * 1024} {}

            static void RotateFile(const std::string &from, const std::string &dst, uint32_t offset)
            {
                std::ifstream in(from, std::ios::binary);
                std::ofstream out(dst, std::ios::binary | std::ios::trunc);
                in.seekg(offset, std::ios::beg);
                out << in.rdbuf();
                in.close();
                out.close();
            }
        } kFile_;

        static inline uint16_t const kConsoleBufferLen{1018};

        static const char *get_level_str(Level lev)
        {
            switch (lev)
            {
                case kVerbose:
                    return " [V] ";
                case kDebug:
                    return " [D] ";
                case kWarning:
                    return " [W] ";
                case kInfo:
                    return " [I] ";
                case kError:
                    return " [E] ";
                case kAlways:
                    return " [A] ";
                default:
                    return " [U] ";
            }
        }
    };

    std::ostringstream os_;
    Level lev_{Level::kWarning};
    char *tag_{const_cast<char *>(LoggerHelper::kConsole_.kDefaultLogTag)};
    bool defer_flush_{false};

    struct FlushState
    {
        std::mutex mtx;
        std::condition_variable cv;
        bool dirty{false};
        std::mutex io_mtx;
        bool stopped{false};
    };

    static inline FlushState *flush_state_{nullptr};

    static FlushState *StartFlusher()
    {
        auto *state = new FlushState();
        flush_state_ = state;
        std::atexit([]()
                    {
                        std::lock_guard<std::mutex> lock(flush_state_->io_mtx);
                        flush_state_->stopped = true;
                    });
        std::thread([state]()
                    {
                        for (;;)
                        {
                            {
                                std::unique_lock<std::mutex> lock(state->mtx);
                                state->cv.wait(lock, [state]() { return state->dirty; });
                            }
                            std::this_thread::sleep_for(std::chrono::milliseconds(200));
                            {
                                std::lock_guard<std::mutex> lock(state->mtx);
                                state->dirty = false;
                            }
                            std::lock_guard<std::mutex> io_lock(state->io_mtx);
                            if (state->stopped)
                            {
                                return;
                            }
                            fflush(stdout);
                            std::lock_guard<std::mutex> lock(file_mtx_);
                            if (LoggerHelper::kFile_.out_.is_open())
                            {
                                LoggerHelper::kFile_.out_.flush();
                            }
                        }
                    }).detach();
        return state;
    }

    bool DeferFlush(const char *msg, uint32_t len) const
    {
        if (!defer_flush_ || std::memchr(msg, '\n', len) != nullptr)
        {
            return false;
        }
        static FlushState *state = StartFlusher();
        {
            std::lock_guard<std::mutex> lock(state->mtx);
            if (state->dirty)
            {
                return true;
            }
            state->dirty = true;
        }
        state->cv.notify_one();
        return true;
    }

    inline void Log(const char *msg, uint32_t len)
    {
        if (lev_ <= Level_  &&  len > 0 && msg != nullptr)
        {
            (this->*func_)(msg, len);
        }
    }

    inline void LogConsole(const char *msg, uint32_t len)
    {

        static std::mutex console_mtx;
        std::lock_guard<std::mutex> lk(console_mtx);

#ifdef __ANDROID__
#define OUT_PUT(...) \
        __android_log_print(ANDROID_LOG_DEBUG, tag_, "%.*s", ##__VA_ARGS__);
#else
#define OUT_PUT(...)  \
        printf("%.*s", ##__VA_ARGS__);
#endif
        auto title = get_log_title_();
        OUT_PUT(static_cast<int>(title.size()), title.c_str());

        char *cur = const_cast<char *>(msg);
        auto remaining = len;
        while (remaining > 0)
        {
            uint32_t chunk = (remaining < LoggerHelper::kConsoleBufferLen) ?
                             remaining : LoggerHelper::kConsoleBufferLen;
            OUT_PUT(chunk, cur);
            cur += chunk;
            remaining -= chunk;
        }
#ifndef __ANDROID__
        if (!DeferFlush(msg, len))
        {
            fflush(stdout);
        }
#endif
    }

    static inline std::mutex file_mtx_;

    void LogFile(const char *msg, uint32_t len)
    {
        static int times;
        std::lock_guard<std::mutex> lock(file_mtx_);

        LoggerHelper::kFile_.out_ << get_log_title_();
        LoggerHelper::kFile_.out_.write(msg, len);
        if (!DeferFlush(msg, len))
        {
            LoggerHelper::kFile_.out_.flush();
        }
        const auto pos = LoggerHelper::kFile_.out_.tellp();
        const uint64_t file_size = pos < 0 ? 0 : static_cast<uint64_t>(pos);
        if (times >= 20 && file_size >= LoggerHelper::kFile_.kMaxSize_)
        {
            LoggerHelper::kFile_.out_.close();
            LoggerHelper::File::RotateFile(LoggerHelper::kFile_.log_path_,
                                           LoggerHelper::kFile_.tmp_path_,
                                           LoggerHelper::kFile_.kNewOffset_);

            LoggerHelper::File::RotateFile(LoggerHelper::kFile_.tmp_path_,
                                           LoggerHelper::kFile_.log_path_,
                                           0);
            LoggerHelper::kFile_.out_.open(LoggerHelper::kFile_.log_path_, std::ios::app | std::ios::binary);
            times = 0;
        }
        ++times;
    }

    using LogFunc = void (My_Log::*)(const char *msg, uint32_t len);
    static inline LogFunc func_{&My_Log::LogConsole};

    std::function<std::string()> get_log_title_{[this]()
                                                {
                                                    return LoggerHelper::get_level_str(lev_);
                                                }};
};

#endif
