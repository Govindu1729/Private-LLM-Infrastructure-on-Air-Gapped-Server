from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
import uuid
from typing import AsyncIterator, Literal, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

log = logging.getLogger("chat_stream")

router = APIRouter(prefix="/api")

VLLM_BASE_URL = os.getenv("VLLM_BASE_URL", "http://127.0.0.1:8002/v1").rstrip("/")
VLLM_MODEL_NAME = os.getenv("VLLM_MODEL_NAME", "qwen4")

class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str

class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    run_id: Optional[str] = None
    temperature: float = 0.7
    max_tokens: int = 2048

def sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

async def _log_event(store, run_id: str, event_type: str, payload: dict) -> None:
    if store is None:
        return
    try:
        result = store.append(run_id, event_type, payload)
        if inspect.isawaitable(result):
            await result
    except Exception:
        log.exception("event store logging failed (ignored)")

async def _stream_chat(req: ChatRequest, store) -> AsyncIterator[str]:
    run_id = req.run_id or uuid.uuid4().hex
    started = time.time()
    n_chunks = 0

    await _log_event(store, run_id, "turn_started", {
        "model": VLLM_MODEL_NAME,
        "n_messages": len(req.messages),
    })
    yield sse({"run_id": run_id})

    payload = {
        "model": VLLM_MODEL_NAME,
        "messages": [m.model_dump() for m in req.messages],
        "stream": True,
        "temperature": req.temperature,
        "max_tokens": req.max_tokens,
    }

    try:
        timeout = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST", f"{VLLM_BASE_URL}/chat/completions", json=payload
            ) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise RuntimeError(f"vLLM returned HTTP {resp.status_code}: {body}")

                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        log.warning("skipping malformed upstream chunk: %r", data[:200])
                        continue

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    text = (choices[0].get("delta") or {}).get("content")
                    if text:
                        n_chunks += 1
                        yield sse({"token": text})

        await _log_event(store, run_id, "turn_completed", {
            "chunks": n_chunks,
            "duration_s": round(time.time() - started, 3),
        })

    except asyncio.CancelledError:
        await _log_event(store, run_id, "turn_cancelled", {"chunks": n_chunks})
        raise

    except Exception as e:
        log.exception("chat stream failed")
        msg = f"{type(e).__name__}: {e}"
        await _log_event(store, run_id, "turn_failed", {"error": msg})
        yield sse({"error": msg})

    yield "data: [DONE]\n\n"

@router.post("/chat/basic")
async def chat_stream(req: ChatRequest, request: Request):
    if not req.messages:
        raise HTTPException(status_code=400, detail="messages must not be empty")

    # Matched to your main.py's app.state.events
    store = getattr(request.app.state, "events", None)

    return StreamingResponse(
        _stream_chat(req, store),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
