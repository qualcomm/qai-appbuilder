//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "response_dispatcher.h"
#include "../chat_request_handler/model_input_builder.h"
#include "../chat_request_handler/message_pre_filter.h"
#include "response_tools.h"
#include "mimicry_recovery.h"
#include "intent_recovery.h"
#include "repeat_gate.h"
#include "rethink_gate.h"

#include "log.h"
#include "../processor/general.h"
#include "../processor/harmony.h"
#include "watermark_provider_host.h"
#include <regex>
#include <algorithm>
#include <chrono>
#include <mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace
{
    constexpr char kMimicryAbortErrMsg[] =
        R"({"error": {"message": "Generation aborted after runaway reasoning-note mimicry without producing a tool call.", "type": "server_error", "code": 500}})";

    bool IsUnknowToolCallJson(const std::string &converted_json_str)
    {
        try
        {
            json obj = json::parse(ResponseTools::extractJsonFromToolCall(converted_json_str));
            return obj.contains("name") && obj["name"].is_string()
                   && obj["name"].get<std::string>() == "unknow";
        }
        catch (...)
        {
            return true;
        }
    }

    bool IsFailureReasonSkipped(ToolCallFailureReason reason, const std::vector<std::string> &skip_reasons)
    {
        const std::string reason_str = ResponseTools::ToolCallFailureReasonToString(reason);
        return std::find(skip_reasons.begin(), skip_reasons.end(), reason_str) != skip_reasons.end();
    }

    std::string BuildToolRepairErrorMessage(ToolCallFailureReason reason, bool xml_format)
    {
        const std::string single_call = xml_format
            ? "single <tool_call> block in the XML format from the tool instructions"
            : "single valid JSON object";
        auto join_known_tool_names = []() -> std::string
        {
            std::string joined;
            for (const auto &kv : PromptOptimizer::GetKnownToolSignatures())
            {
                if (!joined.empty()) joined += ", ";
                joined += kv.first;
            }
            return joined;
        };

        switch (reason)
        {
            case ToolCallFailureReason::kUnknownToolName:
                return "Error: unknown tool name. Available tools: " + join_known_tool_names() +
                       ". Please retry with one of these exact tool names in a " + single_call + ".";
            case ToolCallFailureReason::kMissingRequiredArgs:
                return "Error: missing required argument(s) for the tool you tried to call. "
                       "Please retry with the exact tool name and ALL of its required arguments "
                       "included in a " + single_call + ".";
            case ToolCallFailureReason::kAmbiguousMultipleCalls:
                return xml_format
                    ? "Error: your response contained multiple ambiguous tool call candidates. "
                      "Please output exactly one <tool_call> block in the XML format from the tool instructions."
                    : "Error: your response contained multiple ambiguous tool call candidates. "
                      "Please output exactly one single valid JSON tool_call object.";
            case ToolCallFailureReason::kTruncated:
                return "Error: your tool call output appears to have been truncated. "
                       "Please retry with a shorter, complete, " + single_call + ".";
            case ToolCallFailureReason::kUnparseable:
            case ToolCallFailureReason::kNone:
            default:
                return xml_format
                    ? "Error: invalid tool call format, could not be parsed. "
                      "Please retry with a single complete <tool_call> block in the XML format from the tool "
                      "instructions, no extra text."
                    : "Error: invalid tool call format, could not parse as JSON. "
                      "Please retry with a single valid JSON object, no extra text.";
        }
    }

    std::string TailBytes(const std::string &s, size_t max_bytes)
    {
        if (s.size() <= max_bytes) return s;
        size_t start = s.size() - max_bytes;
        while (start < s.size() && (static_cast<unsigned char>(s[start]) & 0xC0) == 0x80) ++start;
        return s.substr(start);
    }

    struct RepeatGateCounts
    {
        int ledger_total = 0;
        int visible_total = 0;
        int total = 0;
        size_t distinct = 0;
        bool eviction_known = false;
    };

    RepeatGateCounts ComputeRepeatGateCounts(const std::string &store_key, const std::string &session_key,
                                             const json &messages, const std::string &signature)
    {
        auto &store = ToolCallRepetitionStore::GetInstance();
        RepeatGateCounts counts;
        counts.ledger_total = store.PeekTotalCount(store_key, signature);
        counts.visible_total = counts.ledger_total;
        counts.total = counts.ledger_total;
        if (!session_key.empty() && messages.is_array())
        {
            std::vector<size_t> dropped_raw;
            if (MessagePreFilter::GetDroppedRawIndices(session_key, messages, dropped_raw))
            {
                counts.eviction_known = true;
                const auto executed_history = RepeatGateLogic::CollectExecutedOutcomes(messages);
                counts.visible_total = static_cast<int>(
                    RepeatGateLogic::CountVisibleExecutions(executed_history, signature, dropped_raw)) + 1;
                counts.total = std::min(counts.ledger_total, counts.visible_total);
            }
        }
        counts.distinct = static_cast<size_t>(store.PeekDistinctDigestCount(store_key, signature));
        return counts;
    }
}

ResponseDispatcher::ResponseDispatcher(IModelConfig &model_mgr,
                                       ChatHistory &chatHistory,
                                       const ModelInstanceConfig *instance_config) :
        chatHistory(chatHistory),
        model_config_(model_mgr),
        instance_config_(instance_config)
{
    ResetProcessor();
}

void ResponseDispatcher::ResetProcessor()
{
    if (proc_)
    {
        delete proc_;
        proc_ = nullptr;
    }

    PromptType prompt_type = instance_config_
        ? instance_config_->get_prompt_type()
        : model_config_.get_prompt_type();

    switch (int(prompt_type))
    {
        case PromptType::Harmony:
        {
            auto *harmony_proc = new HarmonyProcessor{};
            harmony_proc->SetAnalysisPrefill(
                instance_config_ ? instance_config_->getenableThinking() : model_config_.getenableThinking());
            proc_ = harmony_proc;
            break;
        }
        default:
        {
            auto *general_proc = new GeneralProcessor{};
            general_proc->SetInklingMode(instance_config_ && instance_config_->tool_call_inkling());
            proc_ = general_proc;
        }
    }

    chatHistory.Clear();
}

void ResponseDispatcher::Prepare(ModelInput &model_input,
                                 bool is_tool,
                                 bool is_stream,
                                 const httplib::Request &req,
                                 bool is_dll_mode,
                                 const json *request_data_for_retry)
{
    if (is_dll_mode)
        this->req_ = nullptr;
    else
        this->req_ = &const_cast<httplib::Request &>(req);

    this->model_input_ = model_input;
    is_stream_ = is_stream;
    is_tool_ = is_tool;
    stream_write_failed_.store(false);
    sink_write_wrapped_.store(false);

    this->retry_request_data_ = request_data_for_retry ? *request_data_for_retry : json();
    proc_->Clean();

    status_tool_call_sent_ = false;
    status_code_sent_ = false;

}

void ResponseDispatcher::SendStatusUpdate(httplib::DataSink *sink,
                                          const std::string &status,
                                          const std::string &message)
{
    if (!is_stream_ || !sink)
        return;
    ResponseTools::post_stream_data(*sink, "data",
        ResponseTools::statusDataJson(status, message));
    My_Log{} << "[Status] " << status << ": " << message << std::endl;
}

void ResponseDispatcher::SendKeepAlive(httplib::DataSink *sink)
{
    if (!is_stream_ || !sink)
        return;

    ResponseTools::post_stream_data(*sink, "data",
        ResponseTools::responseDataJson("", "", true));
    My_Log{My_Log::Level::kDebug} << "[KeepAlive] sent empty delta frame" << std::endl;
}

bool ResponseDispatcher::SendResponse(size_t, httplib::DataSink *sink, httplib::Response *res, bool suppress_end_on_overflow)
{
    if (is_stream_ && sink && !sink_write_wrapped_.exchange(true))
    {
        auto original_write = sink->write;
        sink->write = [this, original_write](const char *data, size_t data_length)
        {
            const bool written = original_write(data, data_length);
            if (!written && !stream_write_failed_.exchange(true))
            {
                My_Log{My_Log::Level::kWarning}
                    << "[SendResponse] Client stream write failed; stopping inference.\n";
            }
            return written;
        };
    }

    auto handle = GetEffectiveHandle();
    if (!handle)
    {
        My_Log{My_Log::Level::kError}
            << "[SendResponse] Model handle is null (model may have been unloaded or reset). "
            << "Aborting request instead of crashing." << std::endl;
        constexpr char *null_handle_err =
            R"({"error": {"message": "Model handle unavailable, the model may have been unloaded or reset.", "type": "server_error", "code": 500}})";
        if (is_stream_ && sink)
        {
            ResponseTools::post_stream_data(*sink, "error", null_handle_err, false);
            ResponseTools::post_stream_data(*sink, "data", "[DONE]", true);
        }
        else if (res)
        {
            res->status = 500;
            res->set_content(null_handle_err, MIMETYPE_JSON);
        }
        return false;
    }
    std::string toolResponse;
    std::string finishReason = "stop";
    response_buffer.clear();
    bool isToolResponse = false;
    bool suppression_logged = false;

    bool connection_broken = false;
    bool degenerate_mimicry_stop = false;
    size_t mimicry_tail_tokens = 0;
    bool mimicry_soft_stop = false;
    bool mimicry_soft_retry_used = false;
    bool rethink_stop = false;
    bool rethink_used = false;

    bool extra_retry_used = false;

    std::string repeat_block_body;

    bool layer2_retry_rolled_back = false;
    bool has_harmony_history_snapshot = false;
    std::string snapshot_harmony_history_msg;
    bool snapshot_harmony_is_tool_call = false;
    auto capture_harmony_history_snapshot = [&]()
    {
        if (GetEffectivePromptType() != PromptType::Harmony)
        {
            return;
        }
        auto *harmony_proc_before_retry = dynamic_cast<HarmonyProcessor *>(proc_);
        if (harmony_proc_before_retry)
        {
            snapshot_harmony_history_msg = harmony_proc_before_retry->GetMessageForHistory();
            snapshot_harmony_is_tool_call = harmony_proc_before_retry->IsToolCall();
            has_harmony_history_snapshot = true;
        }
    };

    ResponseTools::BareJsonHoldState bare_json_state;
    bool skip_stream_normalize = false;
    bool harmony_thinking_status_sent = false;
    auto last_hold_keepalive_at = std::chrono::steady_clock::now();

    size_t tool_call_scan_from = 0;
    const auto has_tool_call_marker = [&]()
    {
        constexpr size_t kOverlap = sizeof("<tool_call>") - 2;
        const size_t pos = response_buffer.find("<tool_call>", tool_call_scan_from);
        if (pos != std::string::npos)
        {
            tool_call_scan_from = pos;
            return true;
        }
        tool_call_scan_from = response_buffer.size() > kOverlap ? response_buffer.size() - kOverlap : 0;
        return false;
    };

    auto genie_callback = [&](std::string &message)
    {

        if (!isConnectionAlive())
        {

            connection_broken = true;
            return false;
        }

        if (message.empty())
        {
            SendKeepAlive(sink);
            return true;
        }

#ifndef GENIEAPI_EXPORTS
        My_Log{}.original(true).deferred_flush() << message;
#endif
        if (!skip_stream_normalize)
        {
            proc_->NormalizeStream(message);
            if (message.empty())
            {
                return true;
            }
        }
        std::string chunk = message;

        if (!isToolResponse)
        {
            suppression_logged = false;
        }
        auto result = preprocessStream(chunk, isToolResponse, toolResponse);
        isToolResponse = std::get<0>(result);

        if (GetEffectivePromptType() == PromptType::General)
        {

            chunk = std::get<1>(result);
        }

        if (is_stream_ && sink && GetEffectivePromptType() == PromptType::Harmony)
        {
            const std::string reasoning = proc_->TakeReasoningDelta();
            if (!reasoning.empty())
            {
                ResponseTools::post_stream_data(*sink, "data", ResponseTools::reasoningDataJson(reasoning));
                last_hold_keepalive_at = std::chrono::steady_clock::now();
            }
        }

        if (is_stream_ && sink && GetEffectivePromptType() == PromptType::Harmony &&
            chunk.empty() && !isToolResponse)
        {
            const auto now = std::chrono::steady_clock::now();
            if (!harmony_thinking_status_sent)
            {
                SendStatusUpdate(sink, "thinking", "Thinking...");
                harmony_thinking_status_sent = true;
                last_hold_keepalive_at = now;
            }
            else if (std::chrono::duration_cast<std::chrono::seconds>(
                         now - last_hold_keepalive_at).count() >= 5)
            {
                SendKeepAlive(sink);
                last_hold_keepalive_at = now;
            }
        }

        response_buffer += message;
        if (response_buffer.size() == message.size())
        {
            tool_call_scan_from = 0;
        }

        if (!rethink_used && !model_input_.rethink_text_.empty() && is_tool_
            && GetEffectivePromptType() == PromptType::General && instance_config_)
        {
            const auto &rethink_tools = instance_config_->i_model_config_.GetAdaptiveThinkingConfig().rethink_tools;
            const auto decision = has_tool_call_marker()
                ? RethinkGate::Decide(response_buffer, rethink_tools)
                : RethinkGate::Decision::Pending;
            if (decision != RethinkGate::Decision::Pending)
            {
                rethink_used = true;
                if (decision == RethinkGate::Decision::Rethink)
                {
                    rethink_stop = true;
                    My_Log{My_Log::Level::kWarning}
                        << "[Rethink] Execution tool call detected; stopping no-think generation for adaptive-thinking retry."
                        << std::endl;
                    return false;
                }
            }
        }

        if (is_tool_ && TaskMemoBuilder::IsReasoningNoteMimicry(response_buffer))
        {
            ++mimicry_tail_tokens;
            const auto mimicry_action = MimicryRecovery::Decide(
                mimicry_tail_tokens, mimicry_soft_retry_used, has_tool_call_marker());
            if (mimicry_action == MimicryRecovery::Action::kSoftStop)
            {
                mimicry_soft_stop = true;
                My_Log{My_Log::Level::kWarning}
                    << "[SendResponse] Reasoning-note mimicry passed soft limit after "
                    << mimicry_tail_tokens << " callback chunks; stopping for one soft-landing retry." << std::endl;
                return false;
            }
            if (mimicry_action == MimicryRecovery::Action::kHardStop)
            {
                degenerate_mimicry_stop = true;
                My_Log{My_Log::Level::kWarning}
                    << "[SendResponse] Aborting runaway reasoning-note mimicry without a tool call after "
                    << mimicry_tail_tokens << " callback chunks." << std::endl;
                return false;
            }
        }

        if (is_tool_ && !isToolResponse && GetEffectivePromptType() == PromptType::General)
        {
            ResponseTools::ApplyBareJsonHoldBack(bare_json_state, response_buffer, message, chunk);

            if (bare_json_state.bare_json_hold)
            {

                auto now = std::chrono::steady_clock::now();
                if (std::chrono::duration_cast<std::chrono::seconds>(
                        now - last_hold_keepalive_at).count() >= 5)
                {
                    SendKeepAlive(sink);
                    last_hold_keepalive_at = now;
                }
            }
        }

        if (is_stream_ && sink)
        {

            if (!status_code_sent_ && message.find("```") != std::string::npos)
            {
                SendStatusUpdate(sink, "writing_code", "Writing code...");
                status_code_sent_ = true;
            }
        }

        bool content_sent = false;

        if (!chunk.empty())
        {

            if (is_tool_ && isToolResponse)
            {

                if (!suppression_logged)
                {
                    My_Log{}.original(true) << "\n";
                    My_Log{} << "[Stream] Tool call detected, suppressing output" << std::endl;
                    suppression_logged = true;
                }
                content_sent = true;
            }
            else
            {

                if (is_stream_ && sink)
                {
                    ResponseTools::post_stream_data(*sink, "data",
                        ResponseTools::responseDataJson(chunk, "", true));
                }
                content_sent = true;
            }
        }

        if (is_tool_ && isToolResponse && !GetEffectiveIsOutputAllText())
            return true;

        if (is_stream_ && sink && !content_sent && !chunk.empty())
            ResponseTools::post_stream_data(*sink, "data",
                ResponseTools::responseDataJson(chunk, "", true));
        return true;
    };

    try
    {
        My_Log{}.original(true) << "\n";

        SendStatusUpdate(sink, "inference", "Inferencing...");

        ContextBase::PrefillHeartbeatCallback prefill_heartbeat = nullptr;
        if ((is_stream_ && sink) || (!is_stream_ && req_))
        {
            prefill_heartbeat = [&]() -> bool
            {
                if (!isConnectionAlive())
                {
                    My_Log{My_Log::Level::kWarning}
                        << "[SendResponse] Prefill heartbeat: connection broken, aborting prefill.\n";
                    connection_broken = true;
                    return false;
                }
                if (is_stream_ && sink)
                {
                    SendKeepAlive(sink);
                    if (!isConnectionAlive())
                    {
                        connection_broken = true;
                        return false;
                    }
                }
                return true;
            };
        }

        My_Log{} << "--- Query Context Start ---" << std::endl;
        bool first_query_ok = handle->Query(model_input_, genie_callback, prefill_heartbeat);
        if (rethink_stop && !connection_broken && isConnectionAlive())
        {
            rethink_used = true;
            ModelInput rethink_input = model_input_;
            rethink_input.text_ = model_input_.rethink_text_;
            const auto &at_cfg = instance_config_->i_model_config_.GetAdaptiveThinkingConfig();
            rethink_input.think_time_budget_s_ = at_cfg.time_budget_s;
            rethink_input.think_min_tokens_ = at_cfg.min_tokens;
            rethink_input.think_max_tokens_ = at_cfg.max_tokens;
            rethink_input.think_ctx_reserve_ = at_cfg.ctx_reserve_tokens;
            rethink_input.think_force_min_floor_ = false;

            response_buffer.clear();
            toolResponse.clear();
            isToolResponse = false;
            degenerate_mimicry_stop = false;
            mimicry_tail_tokens = 0;
            mimicry_soft_stop = false;
            proc_->Clean();
            bare_json_state = ResponseTools::BareJsonHoldState();
            harmony_thinking_status_sent = false;
            last_hold_keepalive_at = std::chrono::steady_clock::now();
            rethink_stop = false;

            try
            {
                My_Log{} << "--- Query Context Start ([Rethink]) ---" << std::endl;
                first_query_ok = handle->Query(rethink_input, genie_callback, prefill_heartbeat);
                My_Log{} << "--- Query Context End ([Rethink]) ---" << std::endl;
            }
            catch (const std::exception &e)
            {
                My_Log{My_Log::Level::kError}
                    << "[Rethink] Exception during adaptive-thinking retry: " << e.what() << std::endl;
                first_query_ok = false;
            }
        }
        auto run_soft_landing_retry = [&](const std::string &correction_text, const char *label,
                                          bool skip_checkpoint_save = false)
        {
            try
            {
                json scratch_data = retry_request_data_;
                json assistant_msg;
                assistant_msg["role"] = "assistant";
                assistant_msg["content"] = response_buffer;
                assistant_msg[PromptOptimizer::kServerAuthoredKey] = true;
                json correction_msg;
                correction_msg["role"] = "user";
                correction_msg["content"] = correction_text;
                correction_msg[PromptOptimizer::kServerAuthoredKey] = true;
                scratch_data["messages"].push_back(assistant_msg);
                scratch_data["messages"].push_back(correction_msg);

                auto *mutable_instance_config = const_cast<ModelInstanceConfig *>(instance_config_);
                ChatHistory scratch_chat_history(*mutable_instance_config);
                ModelInputBuilder scratch_builder(scratch_chat_history, mutable_instance_config, scratch_data);

                bool scratch_is_tool = false;
                std::function<bool()> scratch_is_alive_fn = nullptr;
                if (is_stream_ && sink)
                {
                    scratch_is_alive_fn = [sink]() -> bool { return sink->is_writable(); };
                }
                ModelInput scratch_model_input =
                    scratch_builder.Build(scratch_data, scratch_is_tool, scratch_is_alive_fn);
                if (skip_checkpoint_save)
                    scratch_model_input.skip_checkpoint_save_ = true;

                response_buffer.clear();
                toolResponse.clear();
                isToolResponse = false;
                degenerate_mimicry_stop = false;
                mimicry_soft_stop = false;
                mimicry_tail_tokens = 0;
                proc_->Clean();
                is_tool_ = scratch_is_tool;
                bare_json_state = ResponseTools::BareJsonHoldState();
                harmony_thinking_status_sent = false;
                last_hold_keepalive_at = std::chrono::steady_clock::now();

                My_Log{} << "--- Query Context Start (" << label << " soft-landing retry) ---" << std::endl;
                first_query_ok = handle->Query(scratch_model_input, genie_callback, prefill_heartbeat);
                My_Log{} << "--- Query Context End (" << label << " soft-landing retry) ---\n" << std::endl;
            }
            catch (const std::exception &e)
            {
                My_Log{My_Log::Level::kError}
                    << "[SendResponse] Exception during " << label << " soft-landing retry: " << e.what() << std::endl;
                first_query_ok = false;
            }
        };
        if (mimicry_soft_stop && !mimicry_soft_retry_used && !connection_broken
            && instance_config_ && !retry_request_data_.is_null()
            && retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array()
            && RepeatGateLogic::TryConsumeExtraRetry(extra_retry_used))
        {
            mimicry_soft_retry_used = true;
            run_soft_landing_retry(MimicryRecovery::BuildCorrectionMessage(), "mimicry");
        }
        else if (mimicry_soft_stop && !mimicry_soft_retry_used)
        {
            My_Log{My_Log::Level::kWarning}
                << "[SendResponse] Mimicry soft-landing retry skipped: connection_broken=" << connection_broken
                << " instance_config=" << (instance_config_ != nullptr)
                << " retry_data_null=" << retry_request_data_.is_null()
                << " extra_retry_used=" << extra_retry_used << std::endl;
        }
        if (first_query_ok && handle->was_stopped_by_repeat_guard() && !connection_broken
            && instance_config_ && !retry_request_data_.is_null()
            && retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array()
            && response_buffer.find("<tool_call>") == std::string::npos
            && RepeatGateLogic::TryConsumeExtraRetry(extra_retry_used))
        {
            run_soft_landing_retry(MimicryRecovery::BuildRepeatGuardCorrectionMessage(), "repeat-guard");
        }
        if (first_query_ok && !connection_broken && is_tool_ && instance_config_
            && instance_config_->intent_retry_guard() && GetEffectivePromptType() == PromptType::General
            && !retry_request_data_.is_null()
            && retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array()
            && retry_request_data_.contains("tools") && retry_request_data_["tools"].is_array()
            && !retry_request_data_["tools"].empty())
        {
            IntentRecovery::Gate intent_gate;
            intent_gate.enabled = true;
            intent_gate.request_has_tools = true;
            intent_gate.tool_call_seen = isToolResponse || response_buffer.find("<tool_call") != std::string::npos;
            intent_gate.generation_cut_short = handle->was_stopped_by_output_limit()
                                               || handle->was_stopped_by_repeat_guard() || mimicry_soft_stop
                                               || degenerate_mimicry_stop || rethink_stop;
            intent_gate.retry_used = extra_retry_used;
            const std::string intent_reply = extractFinalAnswer(response_buffer);
            if (IntentRecovery::ShouldRetry(intent_gate, intent_reply)
                && RepeatGateLogic::TryConsumeExtraRetry(extra_retry_used))
            {
                My_Log{My_Log::Level::kWarning}
                    << "[IntentGuard] Reply announced an action without a tool call; retrying once. reply_chars="
                    << intent_reply.size() << " tail="
                    << intent_reply.substr(intent_reply.size() > 120 ? intent_reply.size() - 120 : 0) << std::endl;
                run_soft_landing_retry(IntentRecovery::BuildCorrectionMessage(), "intent", true);
                My_Log{} << "[IntentGuard] Retry completed; query_ok=" << (first_query_ok ? 1 : 0)
                         << " tool_call="
                         << ((isToolResponse || response_buffer.find("<tool_call") != std::string::npos) ? 1 : 0)
                         << " reply_chars=" << response_buffer.size() << std::endl;
            }
        }
        bool mimicry_degraded = false;
        if (MimicryRecovery::ShouldDegradeInsteadOfAbort(first_query_ok, degenerate_mimicry_stop, connection_broken,
                                                         response_buffer.size()))
        {
            mimicry_degraded = true;
            first_query_ok = true;
            My_Log{My_Log::Level::kWarning}
                << "[SendResponse] Mimicry hard limit reached; degrading to finish_reason=length. Tail: "
                << response_buffer.substr(response_buffer.size() > 200 ? response_buffer.size() - 200 : 0) << std::endl;
        }
        if (!first_query_ok)
        {

            const char *err = degenerate_mimicry_stop
                ? kMimicryAbortErrMsg
                : R"({"error": {"message": "Model query unavailable or generation failed internally.", "type": "server_error", "code": 500}})";
            if (is_stream_)
            {
                if (!connection_broken && isConnectionAlive())
                {
                    ResponseTools::post_stream_data(*sink, "error", err, false);
                    ResponseTools::post_stream_data(*sink, "data", "[DONE]", true);
                }
            }
            else
            {
                res->status = 500;
                res->set_content(err, MIMETYPE_JSON);
            }
            My_Log{} << "--- Query Context Failed ---\n" << std::endl;
            return false;
        }
        My_Log{}.original(true) << "\n";
        My_Log{} << "--- Query Context End ---\n" << std::endl;

        auto finalize_generation_result = [&]()
        {

            std::string stream_tail = proc_->FlushStream();
            if (!stream_tail.empty() && !connection_broken)
            {
                skip_stream_normalize = true;
                genie_callback(stream_tail);
                skip_stream_normalize = false;
            }

            const bool repeat_stopped = handle->was_stopped_by_repeat_guard();
            if (handle->was_stopped_by_output_limit() || repeat_stopped)
            {
                finishReason = "length";
                My_Log{My_Log::Level::kWarning}
                    << "[SendResponse] Generation stopped due to "
                    << (repeat_stopped ? "degenerate repetition" : "output token limit") << ". "
                    << "finish_reason = \"length\"" << std::endl;
            }

            if (GetEffectivePromptType() == PromptType::Harmony && proc_)
            {
                auto* harmony_proc = dynamic_cast<HarmonyProcessor*>(proc_);
                if (harmony_proc)
                {

                    std::string flushed_final = harmony_proc->FinalizeFinalChannel();
                    if (!flushed_final.empty())
                    {
                        if (ResponseTools::log_inference_stream)
                        {
                            My_Log{My_Log::Level::kInfo}
                                << "[SendResponse] FinalizeFinalChannel flushed " << flushed_final.length()
                                << " bytes of pending final content. "
                                << "Preview: \"" << flushed_final.substr(0, std::min(flushed_final.length(), size_t(80))) << "\""
                                << std::endl;
                        }
                        if (is_stream_ && sink)
                        {
                            ResponseTools::post_stream_data(*sink, "data",
                                ResponseTools::responseDataJson(flushed_final, "", true));
                            if (ResponseTools::log_inference_stream)
                            {
                                My_Log{My_Log::Level::kInfo}
                                    << "[SendResponse] Flushed final content sent to client via SSE." << std::endl;
                            }
                        }
                    }
                    else
                    {
                        if (ResponseTools::log_inference_stream)
                        {
                            My_Log{My_Log::Level::kInfo}
                                << "[SendResponse] FinalizeFinalChannel: no pending final content to flush "
                                << "(normal case when <|return|> was properly received)." << std::endl;
                        }
                    }

                    harmony_proc->FinalizeToolCall();

                    if (harmony_proc->IsToolCall())
                    {
                        isToolResponse = true;
                        toolResponse = harmony_proc->GetToolCallContent();

                    }
                }
            }

            else if (!isToolResponse && is_tool_ && GetEffectivePromptType() == PromptType::General)
            {
                std::string visible_text = extractFinalAnswer(response_buffer);
                std::string wrapped;
                if (ResponseTools::DetectBareToolCall(visible_text, wrapped))
                {
                    isToolResponse = true;
                    toolResponse = wrapped;
                    My_Log{My_Log::Level::kWarning}
                        << "[SendResponse] General format: detected bare JSON tool call (no <tool_call> tag). "
                        << "Preview: " << wrapped.substr(0, std::min(wrapped.size(), size_t(120))) << std::endl;

                }
            }
        };

        finalize_generation_result();
        if (mimicry_degraded && !isToolResponse)
        {
            finishReason = "length";
        }

        if (isToolResponse && instance_config_ && !retry_request_data_.is_null()
            && retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array())
        {

            std::string repetition_gate_key;
            std::string repetition_session_key;
            {
                const auto &guard_cfg = model_config_.GetToolCallRepairConfig().redundant_call_guard;
                if (guard_cfg.enabled)
                {
                    repetition_session_key =
                        TaskMemoBuilder::ComputeFirstMsgKey(retry_request_data_["messages"]);
                    repetition_gate_key =
                        ToolCallRepetitionStore::MakeKey(repetition_session_key, instance_config_->get_model_name());
                }
                if (!repetition_gate_key.empty())
                {
                    size_t orphan_results = 0;
                    const auto executed =
                        RepeatGateLogic::CollectExecutedOutcomes(retry_request_data_["messages"], &orphan_results);

                    std::vector<std::string> hydrate_order;
                    std::vector<std::vector<ToolCallRepetitionStore::HydratedOutcome>> hydrate_groups;
                    for (const auto &item : executed)
                    {
                        size_t slot = hydrate_order.size();
                        for (size_t i = 0; i < hydrate_order.size(); ++i)
                        {
                            if (hydrate_order[i] == item.signature)
                            {
                                slot = i;
                                break;
                            }
                        }
                        if (slot == hydrate_order.size())
                        {
                            hydrate_order.push_back(item.signature);
                            hydrate_groups.emplace_back();
                        }
                        ToolCallRepetitionStore::HydratedOutcome observation;
                        observation.digest = ToolCallRepetitionStore::ResultDigest(item.content);
                        observation.cls = RepeatGateLogic::ClassifyOutcome(item.content);
                        observation.preview = RepeatGateLogic::MakeOutcomePreview(item.content);
                        hydrate_groups[slot].push_back(std::move(observation));
                    }
                    for (size_t i = 0; i < hydrate_order.size(); ++i)
                    {
                        ToolCallRepetitionStore::GetInstance().HydrateOutcomes(
                            repetition_gate_key, hydrate_order[i], hydrate_groups[i]);
                    }
                    My_Log{My_Log::Level::kDebug}
                        << "[ToolCallRepair][Layer2b] Ledger hydrated: " << executed.size()
                        << " executed call(s) across " << hydrate_order.size() << " signature(s), "
                        << orphan_results << " orphan tool result(s) without a matching call." << std::endl;
                }
            }

            const auto &repair_cfg = model_config_.GetToolCallRepairConfig();
            if (repair_cfg.enabled && repair_cfg.internal_retry.max_attempts > 0)
            {
                ToolCallFailureReason preview_reason = ToolCallFailureReason::kNone;
                const std::string preview_converted = ResponseTools::convertToolCallJson(
                    toolResponse, &preview_reason, nullptr, model_input_.tool_schema_.get());

                const bool malformed_needs_retry =
                    IsUnknowToolCallJson(preview_converted)
                    && !IsFailureReasonSkipped(preview_reason, repair_cfg.internal_retry.skip_reasons);

                if (malformed_needs_retry && RepeatGateLogic::TryConsumeExtraRetry(extra_retry_used))
                {
                    My_Log{My_Log::Level::kWarning}
                        << "[ToolCallRepair][Layer2] Malformed tool call detected (reason="
                        << ResponseTools::ToolCallFailureReasonToString(preview_reason)
                        << "). Attempting 1 internal invisible retry (server-side, not visible to client)." << std::endl;

                    const std::string snapshot_response_buffer = response_buffer;
                    const std::string snapshot_tool_response = toolResponse;
                    const std::string snapshot_finish_reason = finishReason;

                    bool retry_yielded_valid_tool_call = false;
                    try
                    {
                        json scratch_data = retry_request_data_;
                        json assistant_msg;
                        assistant_msg["role"] = "assistant";
                        assistant_msg["content"] = response_buffer;
                        json tool_error_msg;
                        tool_error_msg["role"] = "tool";
                        tool_error_msg["content"] = BuildToolRepairErrorMessage(preview_reason, instance_config_->tool_call_xml());
                        scratch_data["messages"].push_back(assistant_msg);
                        scratch_data["messages"].push_back(tool_error_msg);

                        auto *mutable_instance_config = const_cast<ModelInstanceConfig *>(instance_config_);
                        ChatHistory scratch_chat_history(*mutable_instance_config);
                        ModelInputBuilder scratch_builder(scratch_chat_history, mutable_instance_config, scratch_data);

                        bool scratch_is_tool = false;
                        std::function<bool()> scratch_is_alive_fn = nullptr;
                        if (is_stream_ && sink)
                        {
                            scratch_is_alive_fn = [sink]() -> bool { return sink->is_writable(); };
                        }
                        ModelInput scratch_model_input =
                            scratch_builder.Build(scratch_data, scratch_is_tool, scratch_is_alive_fn);

                        capture_harmony_history_snapshot();

                        response_buffer.clear();
                        toolResponse.clear();
                        isToolResponse = false;
                        degenerate_mimicry_stop = false;
                        mimicry_tail_tokens = 0;
                        proc_->Clean();
                        is_tool_ = scratch_is_tool;

                        bare_json_state = ResponseTools::BareJsonHoldState();
                        harmony_thinking_status_sent = false;
                        last_hold_keepalive_at = std::chrono::steady_clock::now();

                        My_Log{} << "--- Query Context Start (Layer2 internal retry) ---" << std::endl;
                        bool retry_query_ok = handle->Query(scratch_model_input, genie_callback, prefill_heartbeat);
                        My_Log{}.original(true) << "\n";
                        My_Log{} << "--- Query Context End (Layer2 internal retry) ---\n" << std::endl;

                        if (retry_query_ok && !connection_broken)
                        {
                            finalize_generation_result();

                            if (isToolResponse)
                            {
                                ToolCallFailureReason retry_reason = ToolCallFailureReason::kNone;
                                const std::string retry_converted = ResponseTools::convertToolCallJson(
                                    toolResponse, &retry_reason, nullptr, model_input_.tool_schema_.get());
                                retry_yielded_valid_tool_call = !IsUnknowToolCallJson(retry_converted);
                                if (!retry_yielded_valid_tool_call)
                                {
                                    My_Log{My_Log::Level::kWarning}
                                        << "[ToolCallRepair][Layer2] Internal retry still malformed (reason="
                                        << ResponseTools::ToolCallFailureReasonToString(retry_reason)
                                        << "). Model likely did not understand the correction hint." << std::endl;
                                }
                            }
                        }
                        else
                        {
                            My_Log{My_Log::Level::kWarning}
                                << "[ToolCallRepair][Layer2] Internal retry Query() failed or connection broke."
                                << std::endl;
                        }
                    }
                    catch (const std::exception &e)
                    {
                        My_Log{My_Log::Level::kError}
                            << "[ToolCallRepair][Layer2] Exception during internal retry: " << e.what() << std::endl;
                        retry_yielded_valid_tool_call = false;
                    }

                    if (retry_yielded_valid_tool_call)
                    {
                        My_Log{} << "[ToolCallRepair][Layer2] Internal retry succeeded, "
                                    "replacing malformed first attempt with corrected result (invisible to client)."
                                 << std::endl;
                    }
                    else
                    {

                        response_buffer = snapshot_response_buffer;
                        toolResponse = snapshot_tool_response;
                        isToolResponse = true;
                        finishReason = snapshot_finish_reason;

                        layer2_retry_rolled_back = true;
                        My_Log{My_Log::Level::kWarning}
                            << "[ToolCallRepair][Layer2] Retry did not help; falling back to existing unknow "
                               "forwarding (unchanged behavior)." << std::endl;
                    }
                }
                else if (!malformed_needs_retry)
                {

                    const auto &rg_cfg = repair_cfg.redundant_call_guard;
                    const bool soft_retry_on = rg_cfg.soft_retry_enabled && rg_cfg.internal_retry_threshold > 0;
                    const bool hard_retry_on = rg_cfg.hard_block_retry_enabled && rg_cfg.hard_block_threshold > 0;
                    auto call_signature = [](const std::string &converted) -> std::string
                    {
                        try
                        {
                            json parsed = json::parse(ResponseTools::extractJsonFromToolCall(converted));
                            const std::string tn = parsed.value("name", std::string());
                            if (!tn.empty())
                                return tn + "|" + parsed.value("arguments", json::object()).dump();
                        }
                        catch (...) {}
                        return std::string();
                    };
                    std::string store_signature;
                    if (rg_cfg.enabled && (soft_retry_on || hard_retry_on) && !repetition_gate_key.empty())
                        store_signature = call_signature(preview_converted);

                    std::string ledger_preview;
                    int ledger_executed = 0;
                    bool gate_wants_soft_retry = false;
                    bool hard_block_pending = false;
                    RepeatGateCounts retry_counts;
                    if (!store_signature.empty())
                    {
                        auto &store = ToolCallRepetitionStore::GetInstance();
                        bool digest_stable = false;
                        store.GetOutcomeSummary(repetition_gate_key, store_signature,
                                                ledger_preview, ledger_executed, digest_stable);
                        retry_counts = ComputeRepeatGateCounts(
                            repetition_gate_key, repetition_session_key, retry_request_data_["messages"],
                            store_signature);
                        const auto retry_decision = ToolCallRepetitionStore::DecideRepeatGate(
                            retry_counts.total, retry_counts.distinct, extra_retry_used,
                            soft_retry_on ? rg_cfg.internal_retry_threshold : 0, rg_cfg.hard_block_threshold);
                        hard_block_pending = retry_decision == ToolCallRepetitionStore::RepeatGate::kHardBlock;
                        gate_wants_soft_retry =
                            retry_decision == ToolCallRepetitionStore::RepeatGate::kSoftRetry
                            || (hard_retry_on && hard_block_pending);
                    }

                    if (gate_wants_soft_retry && !ledger_preview.empty()
                        && RepeatGateLogic::TryConsumeExtraRetry(extra_retry_used))
                    {
                        My_Log{My_Log::Level::kWarning}
                            << "[ToolCallRepair][Layer2b] Non-progressing repeat detected (executed="
                            << ledger_executed << ", total=" << retry_counts.total
                            << ", visible_total=" << retry_counts.visible_total
                            << ", ledger_total=" << retry_counts.ledger_total
                            << ", eviction_known=" << (retry_counts.eviction_known ? 1 : 0)
                            << ", hard_block_pending=" << (hard_block_pending ? 1 : 0)
                            << ", result unchanged). Attempting 1 internal invisible retry with the ledger's "
                               "recorded result (server-side, not visible to client, no prefix checkpoints saved)."
                            << std::endl;

                        const std::string snapshot_response_buffer = response_buffer;
                        const std::string snapshot_tool_response = toolResponse;
                        const std::string snapshot_finish_reason = finishReason;

                        try
                        {
                            json scratch_data = retry_request_data_;
                            json assistant_msg;
                            assistant_msg["role"] = "assistant";
                            assistant_msg["content"] = response_buffer;
                            json tool_note_msg;
                            tool_note_msg["role"] = "tool";
                            tool_note_msg["content"] =
                                RepeatGateLogic::BuildSoftRetryNote(ledger_preview, ledger_executed);
                            scratch_data["messages"].push_back(assistant_msg);
                            scratch_data["messages"].push_back(tool_note_msg);

                            auto *mutable_instance_config = const_cast<ModelInstanceConfig *>(instance_config_);
                            ChatHistory scratch_chat_history(*mutable_instance_config);
                            ModelInputBuilder scratch_builder(scratch_chat_history, mutable_instance_config, scratch_data);
                            if (hard_block_pending)
                                scratch_builder.ForceThinkOnNextBuild();

                            bool scratch_is_tool = false;
                            std::function<bool()> scratch_is_alive_fn = nullptr;
                            if (is_stream_ && sink)
                                scratch_is_alive_fn = [sink]() -> bool { return sink->is_writable(); };
                            ModelInput scratch_model_input =
                                scratch_builder.Build(scratch_data, scratch_is_tool, scratch_is_alive_fn);
                            scratch_model_input.skip_checkpoint_save_ = true;
                            const bool retry_think_open = scratch_model_input.think_time_budget_s_ > 0;

                            capture_harmony_history_snapshot();

                            response_buffer.clear();
                            toolResponse.clear();
                            isToolResponse = false;
                            proc_->Clean();
                            is_tool_ = scratch_is_tool;
                            bare_json_state = ResponseTools::BareJsonHoldState();
                            harmony_thinking_status_sent = false;
                            last_hold_keepalive_at = std::chrono::steady_clock::now();

                            My_Log{} << "--- Query Context Start (Layer2b repetition retry) ---" << std::endl;
                            bool retry_query_ok = handle->Query(scratch_model_input, genie_callback, prefill_heartbeat);
                            My_Log{}.original(true) << "\n";
                            My_Log{} << "--- Query Context End (Layer2b repetition retry) ---\n" << std::endl;

                            if (retry_query_ok && !connection_broken)
                            {
                                finalize_generation_result();
                                const std::string retried_signature = isToolResponse
                                    ? call_signature(ResponseTools::convertToolCallJson(
                                        toolResponse, nullptr, nullptr, model_input_.tool_schema_.get()))
                                    : std::string();
                                My_Log{} << "[ToolCallRepair][Layer2b] Repetition retry completed; "
                                             "replacing repeated call with model's reconsidered response "
                                             "(invisible to client). tool_call=" << (isToolResponse ? 1 : 0)
                                         << ", same_call=" << (retried_signature == store_signature ? 1 : 0)
                                         << ", think_open=" << (retry_think_open ? 1 : 0)
                                         << std::endl;
                            }
                            else
                            {
                                response_buffer = snapshot_response_buffer;
                                toolResponse = snapshot_tool_response;
                                isToolResponse = true;
                                finishReason = snapshot_finish_reason;
                                layer2_retry_rolled_back = true;
                                My_Log{My_Log::Level::kWarning}
                                    << "[ToolCallRepair][Layer2b] Repetition retry Query() failed or "
                                       "connection broke; falling back to original repeated call."
                                    << std::endl;
                            }
                        }
                        catch (const std::exception &e)
                        {
                            response_buffer = snapshot_response_buffer;
                            toolResponse = snapshot_tool_response;
                            isToolResponse = true;
                            finishReason = snapshot_finish_reason;
                            layer2_retry_rolled_back = true;
                            My_Log{My_Log::Level::kError}
                                << "[ToolCallRepair][Layer2b] Exception during repetition retry: "
                                << e.what() << std::endl;
                        }
                    }
                }
            }
        }

        auto finalize_tool_call_layer3 = [&](const char *log_suffix)
        {
            ToolCallFailureReason failure_reason = ToolCallFailureReason::kNone;
            json partial_recovery;
            toolResponse = ResponseTools::convertToolCallJson(toolResponse, &failure_reason, &partial_recovery,
                                                              model_input_.tool_schema_.get());

            {
                const auto skill_mappings = skill_mappings_set_ ? skill_mappings_ : model_config_.GetRuntimeSkillMappings();
                const auto& opt_cfg = model_config_.GetPromptOptimizationConfig();
                toolResponse = ResponseTools::AutoCorrectSkillCall(
                    toolResponse, skill_mappings, opt_cfg.enable_skill_auto_correction);
            }
            My_Log{} << "ResponseDispatcher::SendResponse" << log_suffix << ": \n" << toolResponse << std::endl;

            auto send_tool_call_status_once = [&](const std::string &tool_name)
            {
                if (!status_tool_call_sent_)
                {
                    status_tool_call_sent_ = true;
                    if (is_stream_ && sink)
                    {
                        auto name_status = GetToolCallStatusByName(tool_name);
                        if (!name_status.first.empty())
                        {
                            SendStatusUpdate(sink, name_status.first, name_status.second);
                        }
                        else
                        {
                            SendStatusUpdate(sink, "tool_call", "Calling tool...");
                        }
                    }
                }
            };

            std::string circuit_breaker_key;
            std::string repetition_key;
            std::string think_session_key;
            if (instance_config_ && !retry_request_data_.is_null()
                && retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array())
            {
                const std::string session_key = TaskMemoBuilder::ComputeFirstMsgKey(retry_request_data_["messages"]);
                think_session_key = session_key;
                circuit_breaker_key = ToolCallCircuitBreakerStore::MakeKey(session_key, instance_config_->get_model_name());
                repetition_key = ToolCallRepetitionStore::MakeKey(session_key, instance_config_->get_model_name());
            }
            const bool redundant_guard_enabled = model_config_.GetToolCallRepairConfig().redundant_call_guard.enabled;
            const bool repeat_truncated = handle->was_stopped_by_repeat_guard();
            const bool output_truncated = handle->was_stopped_by_output_limit() || repeat_truncated;

            if (!IsUnknowToolCallJson(toolResponse))
            {

                ToolCallCircuitBreakerStore::GetInstance().RecordSuccess(circuit_breaker_key);

                std::string gate_tool_name;
                std::string gate_signature;
                try
                {
                    json gate_parsed = json::parse(ResponseTools::extractJsonFromToolCall(toolResponse));
                    if (gate_parsed.contains("name") && gate_parsed["name"].is_string())
                        gate_tool_name = gate_parsed["name"].get<std::string>();
                    if (!gate_tool_name.empty())
                        gate_signature = gate_tool_name + "|" + gate_parsed.value("arguments", json::object()).dump();
                }
                catch (...) {}

                bool hard_blocked = false;
                if (redundant_guard_enabled && !gate_signature.empty() && !repetition_key.empty())
                {
                    const auto &gate_cfg = model_config_.GetToolCallRepairConfig().redundant_call_guard;
                    auto &gate_store = ToolCallRepetitionStore::GetInstance();
                    const auto gate_counts = ComputeRepeatGateCounts(
                        repetition_key, think_session_key, retry_request_data_["messages"], gate_signature);
                    const int ledger_total = gate_counts.ledger_total;
                    const int gate_total = gate_counts.total;
                    const int gate_visible_total = gate_counts.visible_total;
                    const bool gate_eviction_known = gate_counts.eviction_known;
                    const size_t gate_distinct = gate_counts.distinct;

                    const auto gate_decision = ToolCallRepetitionStore::DecideRepeatGate(
                        gate_total, gate_distinct, extra_retry_used, 0, gate_cfg.hard_block_threshold);
                    if (gate_decision == ToolCallRepetitionStore::RepeatGate::kHardBlock)
                    {
                        std::string gate_preview;
                        int gate_executed = 0;
                        bool gate_digest_stable = false;
                        gate_store.GetOutcomeSummary(repetition_key, gate_signature, gate_preview,
                                                     gate_executed, gate_digest_stable);

                        const int gate_blocked = gate_store.RecordBlocked(repetition_key, gate_signature);
                        const bool gate_final = gate_cfg.hard_block_stop_after > 0
                            && gate_blocked >= gate_cfg.hard_block_stop_after;
                        repeat_block_body = gate_final
                            ? RepeatGateLogic::BuildHardBlockFinalBody(gate_tool_name, gate_executed,
                                                                      gate_blocked, gate_preview)
                            : RepeatGateLogic::BuildHardBlockBody(gate_tool_name, gate_executed, gate_preview);
                        finishReason = gate_final ? "stop" : "length";
                        isToolResponse = false;
                        toolResponse.clear();
                        hard_blocked = true;
                        My_Log{My_Log::Level::kWarning}
                            << "[ToolCallRepair][Layer2b] HARD BLOCK: '" << gate_tool_name
                            << "' already executed " << gate_executed
                            << " time(s) with an unchanged result (total=" << gate_total
                            << ", distinct_digests=" << gate_distinct
                            << ", blocked_count=" << gate_blocked
                            << ", visible_total=" << gate_visible_total << ", ledger_total=" << ledger_total
                            << ", eviction_known=" << (gate_eviction_known ? 1 : 0)
                            << "); the call is NOT forwarded to the client. Downgrading to plain text with "
                               "finish_reason=\"" << finishReason << "\"" << (gate_final ? " (final stop)" : "")
                            << ". Generated tail: " << TailBytes(response_buffer, 200) << std::endl;

                        try
                        {
                            int tail_identical_calls = 0;
                            size_t history_msgs = 0;
                            std::string last_role;
                            bool last_is_system_nudge = false;
                            if (retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array())
                            {
                                const auto &hist = retry_request_data_["messages"];
                                history_msgs = hist.size();
                                if (!hist.empty() && hist.back().is_object())
                                {
                                    const auto &last_msg = hist.back();
                                    last_role = last_msg.value("role", std::string());
                                    std::string last_text;
                                    if (last_msg.contains("content") && last_msg["content"].is_string())
                                        last_text = last_msg["content"].get<std::string>();
                                    else if (last_msg.contains("content") && last_msg["content"].is_array())
                                    {
                                        for (const auto &part : last_msg["content"])
                                        {
                                            if (part.is_object() && part.contains("text") && part["text"].is_string())
                                            {
                                                last_text = part["text"].get<std::string>();
                                                break;
                                            }
                                        }
                                    }
                                    last_is_system_nudge = last_role == "user" && last_text.rfind("[SYSTEM]", 0) == 0;
                                }
                                for (auto it = hist.rbegin(); it != hist.rend(); ++it)
                                {
                                    if (!it->is_object() || it->value("role", std::string()) != "assistant"
                                        || !it->contains("tool_calls") || !(*it)["tool_calls"].is_array()
                                        || (*it)["tool_calls"].empty() || !(*it)["tool_calls"][0].is_object()
                                        || !(*it)["tool_calls"][0].contains("function"))
                                        continue;
                                    const auto &fn = (*it)["tool_calls"][0]["function"];
                                    std::string hist_args = "{}";
                                    if (fn.contains("arguments") && fn["arguments"].is_string())
                                    {
                                        const json parsed_args = json::parse(fn["arguments"].get<std::string>(), nullptr, false);
                                        if (!parsed_args.is_discarded())
                                            hist_args = parsed_args.dump();
                                    }
                                    else if (fn.contains("arguments") && fn["arguments"].is_object())
                                        hist_args = fn["arguments"].dump();
                                    if (fn.value("name", std::string()) + "|" + hist_args != gate_signature)
                                        break;
                                    ++tail_identical_calls;
                                }
                            }
                            const size_t think_end = response_buffer.find("</think>");
                            const size_t think_begin = response_buffer.find("<think>");
                            const long long think_chars = think_end == std::string::npos ? -1
                                : static_cast<long long>(think_end) - (think_begin == std::string::npos ? 0 : static_cast<long long>(think_begin + 7));
                            const size_t think_conclusion_chars = TaskMemoBuilder::ExtractThinkConclusion(response_buffer).size();
                            const size_t call_pos = response_buffer.find("<tool_call>");
                            My_Log{My_Log::Level::kWarning}
                                << "[ToolCallRepair][Layer2b] DIAG: tail_identical_calls=" << tail_identical_calls
                                << ", history_msgs=" << history_msgs
                                << ", last_msg_role=" << (last_role.empty() ? "?" : last_role)
                                << ", last_msg_is_system_nudge=" << (last_is_system_nudge ? 1 : 0)
                                << ", think_chars=" << think_chars
                                << ", think_conclusion_chars=" << think_conclusion_chars
                                << ", chars_before_call=" << (call_pos == std::string::npos ? -1LL : static_cast<long long>(call_pos))
                                << ", generated_chars=" << response_buffer.size() << std::endl;
                        }
                        catch (...) {}
                    }
                }

                if (!hard_blocked)
                {
                    finishReason = output_truncated ? "length" : "tool_calls";
                    std::string tool_name;
                    try
                    {
                        json parsed = json::parse(ResponseTools::extractJsonFromToolCall(toolResponse));
                        if (parsed.contains("name") && parsed["name"].is_string())
                        {
                            tool_name = parsed["name"].get<std::string>();
                        }
                        if (!tool_name.empty())
                        {
                            const std::string signature = tool_name + "|" + parsed.value("arguments", json::object()).dump();
                            if (redundant_guard_enabled)
                                ToolCallRepetitionStore::GetInstance().RecordCall(repetition_key, signature);
                            const bool reasoning_note_mimicry = TaskMemoBuilder::IsReasoningNoteMimicry(response_buffer);
                            std::string conclusion = reasoning_note_mimicry
                                ? std::string()
                                : TaskMemoBuilder::ExtractThinkConclusion(response_buffer);
                            if (output_truncated && !reasoning_note_mimicry)
                                conclusion += (conclusion.empty() ? "" : " ")
                                    + std::string(repeat_truncated
                                                      ? "this call was cut off because the output started repeating itself after "
                                                      : "this call was cut off by the output token limit after ")
                                    + std::to_string(response_buffer.size()) + " characters, so its arguments are incomplete; "
                                    + std::string(repeat_truncated
                                                      ? "do not repeat content, send a shorter call"
                                                      : "split the content into several smaller calls");
                            if (!conclusion.empty()) {
                                auto compute_tool_call_signature = [](const json& call) {
                                    std::string args = "{}";
                                    try {
                                        if (call.contains("arguments") && call["arguments"].is_string())
                                            args = json::parse(call["arguments"].get<std::string>()).dump();
                                        else if (call.contains("arguments") && call["arguments"].is_object())
                                            args = call["arguments"].dump();
                                    } catch (...) {}
                                    return call.value("name", "") + "|" + args;
                                };
                                const std::string pin_signature = compute_tool_call_signature(parsed);
                                size_t ordinal = 1;
                                if (retry_request_data_.contains("messages") && retry_request_data_["messages"].is_array()) {
                                    for (const auto& message : retry_request_data_["messages"]) {
                                        if (get_json_value(message, "role", BLANK_STRING) != "assistant"
                                            || !message.contains("tool_calls") || !message["tool_calls"].is_array()
                                            || message["tool_calls"].empty() || !message["tool_calls"][0].contains("function"))
                                            continue;
                                        if (compute_tool_call_signature(message["tool_calls"][0]["function"]) == pin_signature)
                                            ++ordinal;
                                    }
                                }
                                TaskMemoBuilder::PinThinkConclusion(
                                    think_session_key,
                                    TaskMemoBuilder::ToolCallOrdinalKey(pin_signature, ordinal),
                                    conclusion);
                            }
                        }
                    }
                    catch (...) {}
                    send_tool_call_status_once(tool_name);
                }
            }
            else
            {
                int consecutive = ToolCallCircuitBreakerStore::GetInstance().RecordLayer3Trigger(circuit_breaker_key);
                My_Log{My_Log::Level::kWarning}
                    << "[ToolCallRepair][Layer3] Layer0/1/2 all failed to recover a valid tool call"
                    << log_suffix << " (reason=" << ResponseTools::ToolCallFailureReasonToString(failure_reason)
                    << ", consecutive_layer3_triggers=" << consecutive << "). Selecting terminal protocol..." << std::endl;

                if (partial_recovery.contains("name") && partial_recovery["name"].is_string()
                    && !partial_recovery["name"].get<std::string>().empty())
                {

                    json best_effort = json::object();
                    best_effort["name"] = partial_recovery["name"];
                    best_effort["arguments"] = partial_recovery.value("arguments", json::object());
                    toolResponse = ResponseTools::wrapJsonInToolCall(best_effort.dump());
                    finishReason = output_truncated ? "length" : "tool_calls";
                    isToolResponse = true;
                    send_tool_call_status_once(partial_recovery["name"].get<std::string>());
                    if (redundant_guard_enabled)
                    {
                        const std::string signature = partial_recovery["name"].get<std::string>() + "|"
                            + best_effort["arguments"].dump();
                        ToolCallRepetitionStore::GetInstance().RecordCall(repetition_key, signature);
                    }
                    My_Log{My_Log::Level::kWarning}
                        << "[ToolCallRepair][Layer3] Case A: emitting real tool_call '"
                        << partial_recovery["name"].get<std::string>()
                        << "' with best-effort (possibly incomplete) arguments." << std::endl;
                }
                else
                {

                    finishReason = "length";
                    isToolResponse = false;
                    toolResponse.clear();
                    My_Log{My_Log::Level::kWarning}
                        << "[ToolCallRepair][Layer3] Case B: no recoverable tool name; downgrading to plain "
                           "text with finish_reason=\"length\" (never \"stop\")." << std::endl;
                }
            }
        };

        bool had_tool_call_attempt = isToolResponse;
        if (had_tool_call_attempt)
        {
            finalize_tool_call_layer3(connection_broken ? " (connection_broken)" : "");
        }
        last_finish_reason_ = finishReason;
        last_tool_response_ = isToolResponse ? toolResponse : std::string();

        if (!had_tool_call_attempt && !bare_json_state.held_visible.empty() && is_stream_ && sink)
        {
            ResponseTools::post_stream_data(*sink, "data",
                ResponseTools::responseDataJson(bare_json_state.held_visible, "", true));
            bare_json_state.held_visible.clear();
        }

        if (!GetEffectiveStatelessMode())
        {

            if (GetEffectivePromptType() == PromptType::Harmony && proc_)
            {

                auto* harmony_proc = dynamic_cast<HarmonyProcessor*>(proc_);
                if (harmony_proc)
                {

                    std::string history_msg = (layer2_retry_rolled_back && has_harmony_history_snapshot)
                                                   ? snapshot_harmony_history_msg
                                                   : harmony_proc->GetMessageForHistory();

                    if (!repeat_block_body.empty())
                    {
                        history_msg = repeat_block_body;
                    }

                    if (layer2_retry_rolled_back && has_harmony_history_snapshot)
                    {
                        const std::string would_be_corrupted = harmony_proc->GetMessageForHistory();
                        My_Log{My_Log::Level::kWarning}
                            << "[ToolCallRepair][Layer2][HistorySnapshot] rollback occurred; using pre-retry "
                               "snapshot for ChatHistory (len=" << history_msg.length()
                            << ") instead of live post-retry proc_ state (len=" << would_be_corrupted.length()
                            << "). Divergence=" << (would_be_corrupted != history_msg ? "YES" : "no (identical)")
                            << std::endl;
                    }

                    if (!history_msg.empty())
                    {
                        chatHistory.AddMessage("assistant", history_msg);

                        const bool is_tool_call_for_log = (layer2_retry_rolled_back && has_harmony_history_snapshot)
                                                               ? snapshot_harmony_is_tool_call
                                                               : harmony_proc->IsToolCall();
                        if (is_tool_call_for_log)
                        {
                            My_Log{My_Log::Level::kDebug} << "[History] ✓ Added tool-related assistant message (full CoT preserved)" << std::endl;
                            My_Log{My_Log::Level::kDebug} << "[History]   - Includes: analysis + commentary + final channels" << std::endl;
                        }
                        else
                        {
                            My_Log{My_Log::Level::kDebug} << "[History] ✓ Added regular assistant message (final channel only)" << std::endl;
                            My_Log{My_Log::Level::kDebug} << "[History]   - CoT (analysis) discarded per Harmony spec" << std::endl;
                        }

                        My_Log{My_Log::Level::kDebug} << "[History]   - Message length: " << history_msg.length() << " bytes" << std::endl;
                    }
                    else
                    {
                        My_Log{My_Log::Level::kInfo}
                            << "[History] ⚠ Empty history message from Harmony processor" << std::endl;
                    }
                }
                else
                {
                    My_Log{My_Log::Level::kError}
                        << "[History] ✗ Failed to cast processor to HarmonyProcessor" << std::endl;

                    chatHistory.AddMessage("assistant", extractFinalAnswer(response_buffer));
                }
            }
            else
            {

                std::string final_answer = !repeat_block_body.empty()
                                                ? repeat_block_body
                                                : ((had_tool_call_attempt && !isToolResponse)
                                                        ? extractSanitizedFinalText(response_buffer)
                                                        : extractFinalAnswer(response_buffer));
                chatHistory.AddMessage("assistant", final_answer);

                My_Log{My_Log::Level::kDebug} << "[History] ✓ Added assistant message (standard format)" << std::endl;
            }
        }
        else
        {
            My_Log{My_Log::Level::kDebug} << "[History] Skipped (numResponse == -1, client manages history)" << std::endl;
        }

        PrintProfile();

        json profile_for_usage = handle->HandleProfile();
        size_t real_prompt_tokens = (profile_for_usage.is_object()
                                      && profile_for_usage.contains("num_prompt_tokens")
                                      && profile_for_usage["num_prompt_tokens"].is_number())
            ? profile_for_usage["num_prompt_tokens"].get<size_t>() : 0;
        size_t real_completion_tokens = (profile_for_usage.is_object()
                                          && profile_for_usage.contains("num_generated_tokens")
                                          && profile_for_usage["num_generated_tokens"].is_number())
            ? profile_for_usage["num_generated_tokens"].get<size_t>() : 0;

        bool overflow_truncated = suppress_end_on_overflow && handle->was_stopped_by_output_limit();
        if (connection_broken)
        {
            My_Log{My_Log::Level::kWarning}
                << "[SendResponse] Connection was broken during generation. "
                << "History and profile stored. Attempting to send end-of-stream markers anyway." << std::endl;

            if (is_stream_ && sink)
            {

                if (had_tool_call_attempt)
                {
                    if (isToolResponse)
                    {

                        std::string content;
                        if (!GetEffectiveIsOutputAllText())
                        {
                            content = ResponseTools::remove_tool_call_content(toolResponse);
                        }
                        if (!content.empty())
                        {
                            content += "\n\n";
                        }
                        std::string response_data = ResponseTools::responseDataJson(content, "", true, toolResponse);
                        My_Log{} << "[Tool Call Response] Sending to client (connection_broken): " << response_data << std::endl;
                        ResponseTools::post_stream_data(*sink, "data", response_data);
                    }
                    else
                    {

                        std::string content = !repeat_block_body.empty()
                                                  ? repeat_block_body
                                                  : extractSanitizedFinalText(response_buffer);
                        if (!content.empty())
                        {
                            ResponseTools::post_stream_data(*sink, "data",
                                ResponseTools::responseDataJson(content, "", true));
                        }
                    }
                }

                if (!overflow_truncated)
                {
                    ResponseTools::post_stream_data(*sink, "data",
                        ResponseTools::responseDataJson("", finishReason, true, "", real_prompt_tokens, real_completion_tokens));
                    ResponseTools::post_stream_data(*sink, "data", "[DONE]", true);
                    My_Log{My_Log::Level::kWarning}
                        << "[SendResponse] End-of-stream markers sent (connection_broken path)." << std::endl;
                }
                else
                {
                    My_Log{My_Log::Level::kWarning}
                        << "[SendResponse] suppress_end_on_overflow=true, skipping [DONE] (connection_broken path). "
                        << "Caller will handle cloud fallback or send end markers." << std::endl;
                }
            }
            return false;
        }

        if (had_tool_call_attempt)
        {
            if (isToolResponse)
            {

                std::string content;

                if (!GetEffectiveIsOutputAllText())
                {
                    content = ResponseTools::remove_tool_call_content(toolResponse);
                }
                if (!content.empty())
                {
                    content += "\n\n";
                }

                if (is_stream_)
                {
                    std::string response_data = ResponseTools::responseDataJson(content, "", true, toolResponse);
                    My_Log{} << "[Tool Call Response] Sending to client: " << response_data << std::endl;
                    ResponseTools::post_stream_data(*sink, "data", response_data);
                }
            }
            else if (is_stream_ && sink)
            {

                std::string content = !repeat_block_body.empty()
                                          ? repeat_block_body
                                          : extractSanitizedFinalText(response_buffer);
                if (!content.empty())
                {
                    ResponseTools::post_stream_data(*sink, "data",
                        ResponseTools::responseDataJson(content, "", true));
                }
            }
        }

        if (is_stream_)
        {
            if (!overflow_truncated)
            {
                ResponseTools::post_stream_data(*sink, "data",
                    ResponseTools::responseDataJson("", finishReason, true, "", real_prompt_tokens, real_completion_tokens));
                ResponseTools::post_stream_data(*sink, "data", "[DONE]", true);
            }
            else
            {
                My_Log{My_Log::Level::kWarning}
                    << "[SendResponse] suppress_end_on_overflow=true, skipping [DONE]. "
                    << "Caller will handle cloud fallback or send end markers." << std::endl;
            }
        }
        else
        {

            std::string content = !repeat_block_body.empty()
                                      ? repeat_block_body
                                      : extractSanitizedFinalText(response_buffer);
            if (WatermarkProviderHost::Instance().HasTextHook())
            {
                const auto* vt = WatermarkProviderHost::Instance().GetVTable();
                char* watermarked = vt->text_hook_apply(content.c_str());
                if (watermarked)
                {
                    content = watermarked;
                    vt->text_hook_free_string(watermarked);
                }
            }
            auto data = ResponseTools::responseDataJson(content, finishReason, false, toolResponse,
                                                         real_prompt_tokens, real_completion_tokens,
                                                         proc_->GetReasoningContent());
            res->set_content(data, MIMETYPE_JSON);
        }
        return true;
    }
    catch (const std::exception &e)
    {
        My_Log{My_Log::Level::kError} << "raise the exception while processing stream response: \n"
                                      << e.what() << "\n";

        if (!is_stream_) {
            res->status = 500;
            res->set_content(R"({"error": {"message": "Internal server error", "type": "server_error", "code": 500}})", MIMETYPE_JSON);
            return false;
        }

        if (!req_->is_connection_closed())
        {
            json error_json;
            if (dynamic_cast<const ReportError *>(&e))
            {
                error_json = {{"error", {{"message", e.what()}, {"type", "report_error"}, {"code", 400}}}};
            }
            else
            {
                error_json = {{"error", {{"message", std::string("Model generation error: ") + e.what()}, {"type", "server_error"}, {"code", 500}}}};
            }
            ResponseTools::post_stream_data(*sink, "error", error_json.dump(), false);
            ResponseTools::post_stream_data(*sink, "data", "[DONE]", true);
        }
        return false;
    }
}

bool ResponseDispatcher::isConnectionAlive() const
{
    if (stream_write_failed_.load())
        return false;
    if (!req_)
        return true;

    auto closed = req_->is_connection_closed();
    if (closed)
    {
        My_Log{My_Log::Level::kError} << "Client connection has been broken (Client or Proxy disconnected proactively)\n" << std::endl;
    }
    return !closed;
}

ResponseDispatcher::~ResponseDispatcher()
{
    if (proc_)
    {
        delete proc_;
        proc_ = nullptr;
    }
}

std::string ResponseDispatcher::extractFinalAnswer(const std::string &output)
{

    if (GetEffectivePromptType() == PromptType::Harmony)
    {

        if (proc_)
        {
            return dynamic_cast<HarmonyProcessor*>(proc_)->GetFinalContent();
        }
        return output;
    }
    else
    {

        const std::string tag = "</think>";
        size_t pos = output.find(tag);
        if (pos != std::string::npos)
        {

            return output.substr(pos + tag.length());
        }
        else
        {

            return output;
        }
    }
}

std::string ResponseDispatcher::extractSanitizedFinalText(const std::string &output)
{

    return ResponseTools::remove_tool_call_content(extractFinalAnswer(output));
}
