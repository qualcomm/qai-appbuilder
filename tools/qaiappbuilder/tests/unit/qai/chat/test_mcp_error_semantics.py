# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""MCP error semantics: isError is a failure, and a received call is never replayed.

* A ``tools/call`` result with ``isError: true`` raises :class:`McpToolError`, so
  the tool port reports ``ok=False`` (persisted / shown as a failed call) with
  the server's text preserved -- it used to be returned as a "successful" string.
* The pooled call path retries ONLY when the request never reached the server
  (:class:`McpRequestNotSentError`). A server that died after the send, or that
  rejected the request (JSON-RPC error), is not re-run: a replay can repeat
  side effects.
* Cancelling a pooled call resets the session, so Stop really stops the tool.
* ``aclose`` kills the whole process tree, and every spawned server joins the
  kill-on-parent-close group.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from qai.chat.adapters import McpServerRegistry, RegistryBackedToolInvocation
from qai.chat.adapters.context_compressor import _result_is_error
from qai.chat.adapters.mcp_client import McpToolInvocationAdapter
from qai.chat.application.ports import ToolInvocationRequest
from qai.chat.application.use_cases._streaming_helpers import wire_card_from_call
from qai.chat.domain.ids import ConversationId, TabId
from qai.chat.domain.mcp_server import McpServerConfig
from qai.chat.infrastructure import mcp_client as infra
from qai.chat.infrastructure.mcp_client import (
    McpConnectionError,
    McpRequestNotSentError,
    McpRpcError,
    McpServerDiedError,
    McpToolError,
    McpTransportClient,
)

# ── fakes ───────────────────────────────────────────────────────────────────


class _FakeProc:
    """Just the bits of ``asyncio.subprocess.Process`` the stdio client touches."""

    def __init__(self) -> None:
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.returncode: int | None = None
        self.pid = 4242
        self.written: list[bytes] = []
        outer = self

        class _Stdin:
            def write(self, data: bytes) -> None:
                outer.written.append(data)

            async def drain(self) -> None:
                return None

        self.stdin = _Stdin()

    async def wait(self) -> int:
        return self.returncode if self.returncode is not None else 0


def _client(timeout_s: float = 5.0) -> tuple[McpTransportClient, _FakeProc]:
    cfg = McpServerConfig(name="srv", command="x", timeout_s=timeout_s)
    c = McpTransportClient(cfg)
    proc = _FakeProc()
    c._proc = proc  # type: ignore[assignment]
    return c, proc


def _feed_reply(proc: _FakeProc, rid: int, result: Any) -> None:
    line = json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}) + "\n"
    proc.stdout.feed_data(line.encode())


def _request(tool: str) -> ToolInvocationRequest:
    return ToolInvocationRequest(
        tab_id=TabId("t"),
        conversation_id=ConversationId("c"),
        tool_name=tool,
        arguments={},
    )


# ── isError -> McpToolError ─────────────────────────────────────────────────


def test_tool_error_is_not_a_connection_error() -> None:
    assert not issubclass(McpToolError, McpConnectionError)
    for cls in (McpRequestNotSentError, McpServerDiedError, McpRpcError):
        assert issubclass(cls, McpConnectionError)


def test_stdio_is_error_result_raises_tool_error_with_the_text() -> None:
    async def go() -> None:
        c, proc = _client()
        _feed_reply(
            proc, 1, {"isError": True, "content": [{"type": "text", "text": "no such file"}]}
        )
        with pytest.raises(McpToolError) as ei:
            await c.call_tool("read", {})
        assert str(ei.value) == "[mcp error] no such file"

    asyncio.run(go())


def test_stdio_normal_result_is_unchanged() -> None:
    async def go() -> str:
        c, proc = _client()
        _feed_reply(proc, 1, {"content": [{"type": "text", "text": "hello"}]})
        return await c.call_tool("read", {})

    assert asyncio.run(go()) == "hello"


def test_is_error_via_registry_invoke_is_ok_false_with_text_preserved() -> None:
    tools = RegistryBackedToolInvocation()
    cfg = McpServerConfig(name="srv", command="x")

    async def invoker(config: McpServerConfig, name: str, args: dict[str, Any]) -> str:
        raise McpToolError("[mcp error] permission denied: /etc/shadow")

    adapter = McpToolInvocationAdapter(
        tool_name="read", config_provider=lambda: cfg, invoker=invoker
    )
    tools.register("srv__read", adapter.invoke, schema=None)

    inv = asyncio.run(tools.invoke(_request("srv__read")))
    assert inv.ok is False
    assert "[mcp error] permission denied: /etc/shadow" in (inv.error_message or "")


def test_sdk_is_error_result_raises_tool_error() -> None:
    result = SimpleNamespace(
        isError=True,
        content=[SimpleNamespace(type="text", text="quota exceeded")],
        structuredContent=None,
    )

    class _Session:
        async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
            return result

    async def go() -> None:
        c = McpTransportClient(McpServerConfig(name="srv", command="x"))
        c._sdk_session = _Session()  # type: ignore[assignment]
        with pytest.raises(McpToolError, match=r"^\[mcp error\] quota exceeded$"):
            await c.call_tool("t", {})

    asyncio.run(go())


def test_structured_content_is_appended_when_there_is_no_text_block() -> None:
    stdio = infra._render_tool_result(
        {
            "content": [{"type": "image", "data": "AA==", "mimeType": "image/png"}],
            "structuredContent": {"temp": 21},
        }
    )
    assert stdio.endswith('{"temp": 21}')

    sdk = infra._render_sdk_tool_result(
        SimpleNamespace(isError=False, content=[], structuredContent={"temp": 21})
    )
    assert sdk == '{"temp": 21}'

    # A text block wins: structured content is not duplicated.
    with_text = infra._render_sdk_tool_result(
        SimpleNamespace(
            isError=False,
            content=[SimpleNamespace(type="text", text="21C")],
            structuredContent={"temp": 21},
        )
    )
    assert with_text == "21C"


# ── stdio transport: not-sent vs died-after-send vs rpc error ──────────────


def test_rpc_on_a_closed_stdout_is_request_not_sent() -> None:
    async def go() -> None:
        c, proc = _client()
        proc.stdout.feed_eof()
        with pytest.raises(McpRequestNotSentError, match="server closed connection"):
            await c._rpc("tools/call", {"name": "t", "arguments": {}})
        assert proc.written == []  # nothing was sent

    asyncio.run(go())


def test_rpc_on_an_exited_process_is_request_not_sent() -> None:
    async def go() -> None:
        c, proc = _client()
        proc.returncode = 1
        with pytest.raises(McpRequestNotSentError):
            await c._rpc("tools/call", {"name": "t", "arguments": {}})
        assert proc.written == []

    asyncio.run(go())


def test_eof_after_the_send_is_server_died() -> None:
    async def go() -> None:
        c, proc = _client()

        async def close_later() -> None:
            await asyncio.sleep(0.05)
            proc.stdout.feed_eof()

        task = asyncio.ensure_future(close_later())
        with pytest.raises(McpServerDiedError, match="server closed connection") as ei:
            await c._rpc("tools/call", {"name": "t", "arguments": {}})
        await task
        assert "after the call was sent" in str(ei.value)
        assert len(proc.written) == 1

    asyncio.run(go())


def test_json_rpc_error_is_rpc_error_with_the_old_text() -> None:
    with pytest.raises(McpRpcError, match=r"^rpc_error: Unknown tool$"):
        infra._unwrap_rpc_result({"id": 1, "error": {"code": -32602, "message": "Unknown tool"}})


# ── pooled call: what is (not) retried ─────────────────────────────────────


class _FakeClient:
    def __init__(self, outcome: Any) -> None:
        self._outcome = outcome
        self.calls = 0

    def is_alive(self) -> bool:
        return True

    async def call_tool(self, name: str, args: dict[str, Any]) -> str:
        self.calls += 1
        if self._outcome == "hang":
            await asyncio.sleep(3600)
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome

    async def aclose(self) -> None:
        return None


def _registry(tmp_path: Any) -> McpServerRegistry:
    return McpServerRegistry(
        tools=RegistryBackedToolInvocation(),
        config_path=tmp_path / "mcp_servers.json",
        enabled=False,
        secret_store=None,
        ssl_verify=True,
        ssl_verify_provider=None,
        edition="internal",
    )


def _wire(reg: McpServerRegistry, clients: list[_FakeClient]) -> dict[str, int]:
    seen = {"acquire": 0, "close": 0}

    async def acquire(cfg: McpServerConfig, **_: Any) -> _FakeClient:
        seen["acquire"] += 1
        return clients.pop(0)

    async def close(name: str) -> None:
        seen["close"] += 1

    reg._acquire_client = acquire  # type: ignore[method-assign]
    reg._close_pooled = close  # type: ignore[method-assign]
    return seen


_CFG = McpServerConfig(name="srv", command="x")


def test_a_server_that_died_after_the_send_is_not_re_run(tmp_path: Any) -> None:
    reg = _registry(tmp_path)
    died = _FakeClient(McpServerDiedError("server closed connection after the call was sent"))
    spare = _FakeClient("SHOULD NOT BE USED")
    seen = _wire(reg, [died, spare])

    with pytest.raises(McpServerDiedError) as ei:
        asyncio.run(reg._pool_call_tool(_CFG, "write", {}))

    assert (died.calls, spare.calls) == (1, 0)
    assert seen == {"acquire": 1, "close": 1}
    assert "do not blindly re-run" in str(ei.value)
    assert isinstance(ei.value.__cause__, McpServerDiedError)


def test_a_plain_os_error_mid_call_is_not_re_run_either(tmp_path: Any) -> None:
    reg = _registry(tmp_path)
    broken, spare = _FakeClient(BrokenPipeError("pipe")), _FakeClient("SHOULD NOT BE USED")
    seen = _wire(reg, [broken, spare])
    with pytest.raises(McpServerDiedError, match="do not blindly re-run"):
        asyncio.run(reg._pool_call_tool(_CFG, "write", {}))
    assert spare.calls == 0 and seen["close"] == 1


def test_a_json_rpc_error_is_not_retried_and_keeps_the_session(tmp_path: Any) -> None:
    reg = _registry(tmp_path)
    rejected, spare = _FakeClient(McpRpcError("rpc_error: bad params")), _FakeClient("x")
    seen = _wire(reg, [rejected, spare])
    with pytest.raises(McpRpcError, match="bad params"):
        asyncio.run(reg._pool_call_tool(_CFG, "t", {}))
    assert spare.calls == 0
    assert seen == {"acquire": 1, "close": 0}


def test_a_tool_error_is_not_retried_and_keeps_the_session(tmp_path: Any) -> None:
    reg = _registry(tmp_path)
    failed, spare = _FakeClient(McpToolError("[mcp error] nope")), _FakeClient("x")
    seen = _wire(reg, [failed, spare])
    with pytest.raises(McpToolError):
        asyncio.run(reg._pool_call_tool(_CFG, "t", {}))
    assert spare.calls == 0
    assert seen == {"acquire": 1, "close": 0}


def test_a_request_that_was_never_sent_is_retried_once(tmp_path: Any) -> None:
    reg = _registry(tmp_path)
    dead, fresh = _FakeClient(McpRequestNotSentError("write_failed: pipe")), _FakeClient("ok")
    seen = _wire(reg, [dead, fresh])
    assert asyncio.run(reg._pool_call_tool(_CFG, "t", {})) == "ok"
    assert (dead.calls, fresh.calls) == (1, 1)
    assert seen == {"acquire": 2, "close": 1}


def test_cancelling_a_pooled_call_resets_the_session(tmp_path: Any) -> None:
    reg = _registry(tmp_path)
    hanging = _FakeClient("hang")
    seen = _wire(reg, [hanging])

    async def go() -> None:
        task = asyncio.ensure_future(reg._pool_call_tool(_CFG, "t", {}))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert hanging.calls == 1
    assert seen == {"acquire": 1, "close": 1}


# ── process tree cleanup ────────────────────────────────────────────────────


def test_aclose_kills_the_process_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[Any] = []

    async def fake_terminate(proc: Any) -> None:
        killed.append(proc)
        proc.returncode = 1

    monkeypatch.setattr(infra, "terminate_process_tree", fake_terminate)

    async def go() -> _FakeProc:
        c, proc = _client()
        await c.aclose()
        await c.aclose()  # idempotent: the second call is a no-op
        return proc

    proc = asyncio.run(go())
    assert killed == [proc]


def test_aclose_survives_a_failing_tree_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(proc: Any) -> None:
        raise OSError("taskkill missing")

    monkeypatch.setattr(infra, "terminate_process_tree", boom)

    async def go() -> None:
        c, _ = _client()
        await c.aclose()
        assert c._proc is None

    asyncio.run(go())


def test_spawned_server_is_assigned_to_the_kill_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assigned: list[int] = []

    class _Group:
        def assign(self, pid: int) -> bool:
            assigned.append(pid)
            return True

    async def fake_exec(*args: Any, **kwargs: Any) -> _FakeProc:
        return _FakeProc()

    monkeypatch.setattr(infra, "_kill_group", _Group)
    monkeypatch.setattr(infra.asyncio, "create_subprocess_exec", fake_exec)

    async def go() -> None:
        c = McpTransportClient(McpServerConfig(name="srv", command="x"))
        await c._spawn_stdio()

    asyncio.run(go())
    assert assigned == [4242]


def test_kill_group_failure_never_blocks_a_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Broken:
        def assign(self, pid: int) -> bool:
            raise RuntimeError("no job object")

    monkeypatch.setattr(infra, "_kill_group", _Broken)
    infra._assign_to_kill_group(1)  # must not raise
    infra._assign_to_kill_group(None)


# ── sentinel recognition ────────────────────────────────────────────────────


def test_mcp_error_prefix_is_recognised_as_an_error() -> None:
    assert _result_is_error("[mcp error] server no longer registered")

    call = {"id": "c1", "type": "function", "function": {"name": "srv__t", "arguments": "{}"}}
    card = wire_card_from_call(call, {"c1": "[mcp error] boom"}, {})
    assert card is not None and card["status"] == "error"
