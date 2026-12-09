"""
ModelRouter: server-side model dispatch + SSE normalization.
Deps: fastapi, httpx>=0.27 (install into a venv under /data).
"""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx

log = logging.getLogger("model_router")

ModelId = Literal["qwen4", "qwen27b"]


@dataclass(frozen=True, slots=True)
class UpstreamSpec:
    url: str
    # Must match the runtime's served name. vLLM rejects unknown names (404);
    # llama.cpp accepts any value. Verify with: curl localhost:8002/v1/models
    served_model: str


UPSTREAMS: Mapping[ModelId, UpstreamSpec] = {
    "qwen4": UpstreamSpec(
        url="http://127.0.0.1:8012/v1/chat/completions",
        served_model="qwen4-35b-a3b",
    ),
    "qwen27b": UpstreamSpec(
        url="http://127.0.0.1:8002/v1/chat/completions",
        served_model="qwen3.8-27b-fp8",
    ),
}

# Allowlist: never forward arbitrary client fields to the runtimes.
FORWARDED_FIELDS = frozenset({
    "messages", "tools", "tool_choice", "temperature", "top_p",
    "max_tokens", "stop", "chat_template_kwargs",
})

TIMEOUT = httpx.Timeout(connect=5.0, read=600.0, write=30.0, pool=5.0)


class UnknownModelError(ValueError):
    pass


def _sse(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False, separators=(',', ':'))}\n\n"


def _error(message: str) -> dict[str, Any]:
    return {"error": {"message": message}}


DONE = "data: [DONE]\n\n"


class StreamNormalizer:
    """Stateful per-stream normalizer. Single place for runtime-specific quirks."""

    def __init__(self, model_id: str, request_id: str) -> None:
        self.model_id = model_id
        self.request_id = request_id
        self._calls: dict[int, dict[str, str]] = {}
        self._finished = False

    @property
    def finished(self) -> bool:
        return self._finished

    def feed(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        """Convert one upstream chunk into zero or more canonical chunks."""
        if "error" in raw:
            return [_error(json.dumps(raw["error"], ensure_ascii=False)[:500])]

        events: list[dict[str, Any]] = []
        for choice in raw.get("choices") or []:
            d_in = choice.get("delta") or {}
            delta: dict[str, Any] = {}

            if d_in.get("content"):
                delta["content"] = d_in["content"]
            if d_in.get("reasoning_content"):
                delta["reasoning_content"] = d_in["reasoning_content"]

            tcs = self._tool_deltas(d_in.get("tool_calls"))
            if tcs:
                delta["tool_calls"] = tcs

            finish = choice.get("finish_reason")
            if finish:
                finish = self._normalize_finish(finish)
                self._finished = True

            if delta or finish:
                events.append(self._envelope(delta, finish))
        return events

    def tool_calls(self) -> list[dict[str, Any]]:
        """OpenAI-shaped accumulated tool calls, usable by _dispatch_tool."""
        return [
            {"id": s["id"], "type": "function",
             "function": {"name": s["name"], "arguments": s["arguments"]}}
            for _, s in sorted(self._calls.items())
        ]

    # ---- internals -------------------------------------------------------

    def _tool_deltas(self, tcs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if not tcs:
            return []
        out: list[dict[str, Any]] = []
        for pos, tc in enumerate(tcs):
            idx = tc.get("index")
            if idx is None:  # some llama.cpp builds omit index
                idx = pos
            slot = self._calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
            if not slot["id"]:
                slot["id"] = tc.get("id") or f"call_{uuid.uuid4().hex[:12]}"

            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["name"] = fn["name"]

            args = fn.get("arguments") or ""
            if not isinstance(args, str):  # some servers send pre-parsed objects
                args = json.dumps(args, ensure_ascii=False)
            slot["arguments"] += args

            out.append({
                "index": idx,
                "id": slot["id"],
                "type": "function",
                "function": {"name": slot["name"], "arguments": args},
            })
        return out

    def _normalize_finish(self, reason: str) -> str:
        if self._calls and reason in {"stop", "tool_calls", "function_call"}:
            return "tool_calls"
        return reason

    def _envelope(self, delta: dict[str, Any], finish: str | None) -> dict[str, Any]:
        return {
            "id": self.request_id,
            "object": "chat.completion.chunk",
            "model": self.model_id,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }


class ModelRouter:
    def __init__(
        self,
        upstreams: Mapping[ModelId, UpstreamSpec] = UPSTREAMS,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._upstreams = upstreams
        self._client = client or httpx.AsyncClient(
            timeout=TIMEOUT,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=8),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def resolve(self, model_id: str) -> UpstreamSpec:
        try:
            return self._upstreams[model_id]  # type: ignore[index]
        except KeyError:
            raise UnknownModelError(model_id) from None

    def stream(
        self,
        model_id: str,
        body: Mapping[str, Any],
        request_id: str | None = None,
    ) -> AsyncIterator[str]:
        """Validates synchronously (so the route can 4xx), then returns the SSE generator."""
        spec = self.resolve(model_id)
        rid = request_id or f"chatcmpl-{uuid.uuid4().hex}"
        return self._stream(model_id, spec, body, rid)

    def _build_payload(self, spec: UpstreamSpec, body: Mapping[str, Any]) -> dict[str, Any]:
        payload = {k: v for k, v in body.items() if k in (set(FORWARDED_FIELDS) | {"chat_template_kwargs", "temperature", "max_tokens"}) and v is not None}
        payload["model"] = spec.served_model
        payload["stream"] = True
        return payload

    async def _stream(
        self,
        model_id: str,
        spec: UpstreamSpec,
        body: Mapping[str, Any],
        rid: str,
    ) -> AsyncIterator[str]:
        norm = StreamNormalizer(model_id, rid)
        payload = self._build_payload(spec, body)
        try:
            async with self._client.stream(
                "POST", spec.url, json=payload,
                headers={"Accept": "text/event-stream"},
            ) as resp:
                if resp.status_code != 200:
                    detail = (await resp.aread()).decode("utf-8", "replace")[:500]
                    log.error("upstream %s HTTP %s: %s", model_id, resp.status_code, detail)
                    yield _sse(_error(f"{model_id} upstream returned HTTP {resp.status_code}"))
                else:
                    async for ev in self._consume(resp, norm):
                        yield ev
                    if not norm.finished:
                        yield _sse(_error("upstream closed before finish_reason"))
        except httpx.ConnectError:
            log.error("runtime for %s unreachable", model_id)
            yield _sse(_error(f"{model_id} runtime unreachable"))
        except httpx.TimeoutException:
            yield _sse(_error(f"{model_id} upstream timed out"))
        except httpx.HTTPError:
            log.exception("transport error for %s", model_id)
            yield _sse(_error(f"{model_id} transport error"))
        # Client disconnect raises GeneratorExit at a yield above. That skips
        # this point and closes the upstream response, so llama.cpp stops decoding.
        yield DONE

    async def _consume(self, resp: httpx.Response, norm: StreamNormalizer) -> AsyncIterator[str]:
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):  # skips blanks and ": ping" comments
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                raw = json.loads(data)
            except json.JSONDecodeError:
                log.warning("skipping malformed upstream chunk: %.200s", data)
                continue
            for ev in norm.feed(raw):
                yield _sse(ev)
