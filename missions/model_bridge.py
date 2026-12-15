# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Separate, authenticated local inference bridge for the six mission tools.

The existing narration bridge remains text-only. This server has no robot,
speech, filesystem or generic proxy routes, and never executes a tool itself.
"""
from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import socket
import threading

from guardrails.bridge import Bridge, BridgeError, RateLimit, _fields, _json, make_server
from missions.tools import TOOL_BY_NAME, TOOL_SCHEMAS, validate_arguments

MAX_MESSAGES = 32
MAX_TEXT_CHARS = 14000
MAX_TOKENS = 200
MODEL_TIMEOUT = 30
MAX_RESPONSE = 32768


def _tool_calls(value):
    if not isinstance(value, list) or len(value) != 1:
        raise BridgeError(400, "Call exactly one mission tool per model turn.")
    call = value[0]
    _fields(call, {"id", "type", "function"})
    if not isinstance(call["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", call["id"]) or call["type"] != "function":
        raise BridgeError(400, "Invalid mission tool-call identifier or type.")
    _fields(call["function"], {"name", "arguments"})
    arguments = call["function"]["arguments"]
    if not isinstance(arguments, str) or len(arguments) > 2000:
        raise BridgeError(400, "Tool arguments must be bounded JSON text.")
    try:
        validate_arguments(call["function"]["name"], _json(arguments))
    except (ValueError, TypeError, RecursionError):
        raise BridgeError(400, "Unknown tool or invalid mission tool arguments.") from None
    return value


class MissionModelBridge(Bridge):
    def __init__(self, token, model_url="http://127.0.0.1:8081/v1", model_name="nemotron-3.5-bolt-e4b-q4km"):
        super().__init__(token, model_url=model_url, model_name=model_name)
        self.generation_limit = RateLimit(24, .5)

    def model_payload(self, body):
        _fields(body, {"model", "messages"}, {"max_tokens", "max_completion_tokens", "temperature", "top_p",
                "stream", "tools", "tool_choice", "parallel_tool_calls", "chat_template_kwargs",
                "reasoning", "reasoning_effort", "think"})
        if body["model"] != self.model_name:
            raise BridgeError(400, "Only the configured local mission model is available.")
        limits = [key for key in ("max_tokens", "max_completion_tokens") if key in body]
        if len(limits) != 1 or type(body[limits[0]]) is not int or not 1 <= body[limits[0]] <= MAX_TOKENS:
            raise BridgeError(400, "Specify one integer output limit from 1 to 200 tokens.")
        if body.get("stream", False) is not False or body.get("parallel_tool_calls", False) is not False:
            raise BridgeError(400, "Streaming and parallel calls are disabled.")
        offered = body.get("tools", [])
        if not isinstance(offered, list) or len(offered) not in (0, len(TOOL_SCHEMAS)):
            raise BridgeError(400, "Use the exact six mission tool schemas.")
        if offered:
            try:
                names = [item["function"]["name"] for item in offered]
                if set(names) != set(TOOL_BY_NAME) or any(item != TOOL_BY_NAME[item["function"]["name"]] for item in offered):
                    raise ValueError()
            except (TypeError, KeyError, ValueError):
                raise BridgeError(400, "Use the exact six mission tool schemas.") from None
        if body.get("tool_choice", "auto" if offered else "none") not in (("auto", "none") if offered else ("none",)):
            raise BridgeError(400, "Unsupported mission tool choice.")
        for key, upper in (("temperature", 1), ("top_p", 1)):
            if key in body and (type(body[key]) not in (int, float) or not math.isfinite(body[key]) or not 0 <= body[key] <= upper):
                raise BridgeError(400, "Unsupported sampling value.")
        if body.get("think", False) is not False or body.get("reasoning_effort", "none") != "none":
            raise BridgeError(400, "Thinking must be disabled.")
        if "reasoning" in body and body["reasoning"] not in ({"enabled": False}, {"enabled": False, "effort": "none"}):
            raise BridgeError(400, "Reasoning must be disabled.")
        if body.get("chat_template_kwargs", {"enable_thinking": False}) != {"enable_thinking": False}:
            raise BridgeError(400, "Only disabled thinking is supported.")
        messages = body["messages"]
        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
            raise BridgeError(400, "Mission message history exceeds its bound.")
        pending, seen, total = {}, set(), 0
        for index, message in enumerate(messages):
            _fields(message, {"role", "content"}, {"tool_calls", "tool_call_id", "name"})
            role, content = message["role"], message["content"]
            if role not in ("system", "user", "assistant", "tool") or (content is not None and not isinstance(content, str)):
                raise BridgeError(400, "Only text mission messages are permitted.")
            if content is None and not (role == "assistant" and message.get("tool_calls")):
                raise BridgeError(400, "Text content is required.")
            if role == "system" and index != 0:
                raise BridgeError(400, "System instructions must be first.")
            total += len(content or "")
            if ("tool_call_id" in message or "name" in message) and role != "tool":
                raise BridgeError(400, "Tool identifiers belong to tool results.")
            if role == "tool":
                call_id = message.get("tool_call_id")
                if not isinstance(call_id, str) or call_id not in pending or "tool_calls" in message:
                    raise BridgeError(400, "Tool result does not match a pending call.")
                if "name" in message and message["name"] != pending[call_id]:
                    raise BridgeError(400, "Tool result name does not match its call.")
                pending.pop(call_id)
            elif pending:
                raise BridgeError(400, "Each tool call requires its result before another message.")
            if "tool_calls" in message:
                if role != "assistant":
                    raise BridgeError(400, "Only the assistant may request a tool.")
                for call in _tool_calls(message["tool_calls"]):
                    if call["id"] in seen:
                        raise BridgeError(400, "Tool identifiers cannot be reused.")
                    seen.add(call["id"])
                    pending[call["id"]] = call["function"]["name"]
                    total += len(call["function"]["arguments"])
        if pending or total > MAX_TEXT_CHARS:
            raise BridgeError(400, "Incomplete or oversized mission context.")
        result = dict(body)
        result.update(stream=False, parallel_tool_calls=False, chat_template_kwargs={"enable_thinking": False})
        return result

    def _completion(self, result):
        if not isinstance(result, dict) or not isinstance(result.get("choices"), list) or len(result["choices"]) != 1:
            raise BridgeError(502, "Invalid model completion.")
        choice = result["choices"][0]
        if isinstance(choice, dict) and choice.get("finish_reason") == "length":
            raise BridgeError(502, "Mission response was truncated; completion is not established.")
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise BridgeError(502, "Invalid model message.")
        content = message.get("content")
        if content is not None and (not isinstance(content, str) or len(content) > 3000):
            raise BridgeError(502, "Invalid model text.")
        clean_message = {"role": "assistant", "content": content or ""}
        if message.get("tool_calls"):
            try:
                clean_message["tool_calls"] = _tool_calls(message["tool_calls"])
            except BridgeError:
                raise BridgeError(502, "The model returned an unsupported mission tool call.") from None
        clean = {key: result[key] for key in ("id", "object", "created", "model", "usage") if key in result}
        clean["choices"] = [{"index": 0, "finish_reason": "tool_calls" if "tool_calls" in clean_message else "stop",
                             "message": clean_message}]
        return clean

    def proxy_model(self, path, body=None):
        if body is None:
            return {"object": "list", "data": [{"id": self.model_name, "object": "model", "context_length": 4096}]}
        if not self.generation_limit.accept():
            raise BridgeError(429, "Mission inference request budget exceeded.")
        if not self.model_lock.acquire(blocking=False):
            raise BridgeError(429, "Mission inference is busy.")
        connection, timer = None, None
        try:
            connection = http.client.HTTPConnection(self.model_host, self.model_port, timeout=2)
            connection.connect()
            upstream = connection.sock
            def expire():
                try:
                    upstream.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            timer = threading.Timer(MODEL_TIMEOUT, expire)
            timer.daemon = True
            timer.start()
            upstream.settimeout(MODEL_TIMEOUT)
            connection.request("POST", "/v1/chat/completions", json.dumps(body, allow_nan=False).encode(),
                               {"Content-Type": "application/json", "Connection": "close"})
            response = connection.getresponse()
            if response.status != 200:
                raise BridgeError(502, "The local model rejected the mission request.")
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise BridgeError(502, "The model response exceeded its size limit.")
            return self._completion(_json(raw))
        except BridgeError:
            raise
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            raise BridgeError(502, "The local mission model is unavailable.") from None
        finally:
            if timer:
                timer.cancel()
            if connection:
                connection.close()
            self.model_lock.release()

    def dispatch(self, method, path, body=None):
        if method == "GET" and path == "/health":
            return {"ok": True, "service": "mission_model_bridge", "tools": sorted(TOOL_BY_NAME)}
        if method == "GET" and path == "/v1/models":
            return self.proxy_model(path)
        if method == "POST" and path == "/v1/chat/completions":
            return self.proxy_model(path, self.model_payload(body))
        raise BridgeError(404, "Only mission inference routes are available.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8797)
    args = parser.parse_args(argv)
    try:
        bridge = MissionModelBridge(os.environ.get("MISSION_BRIDGE_TOKEN"),
                 model_url=os.environ.get("MISSION_UPSTREAM_MODEL_URL", "http://127.0.0.1:8081/v1"),
                 model_name=os.environ.get("MISSION_MODEL_NAME", "nemotron-3.5-bolt-e4b-q4km"))
    except ValueError as exc:
        parser.error(str(exc))
    server = make_server(bridge, args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
