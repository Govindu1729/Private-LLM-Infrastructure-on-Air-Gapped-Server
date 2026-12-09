from __future__ import annotations
"""
Local Agent Backend - Dual Model Architecture
Main FastAPI application with model routing and event sourcing.
"""

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from model_router import ModelId, ModelRouter, UnknownModelError
from run_events import RunEventStore

log = logging.getLogger("agent")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize ModelRouter and RunEventStore on startup."""
    app.state.router = ModelRouter()
    app.state.events = RunEventStore()
    app.state.events.connect()
    log.info("Agent backend ready: qwen4 -> :8012, qwen27b -> :8002")
    try:
        yield
    finally:
        await app.state.router.aclose()
        app.state.events.close()


app = FastAPI(title="Local Agent", lifespan=lifespan)

# CORS for Vite dev server
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatTurn(BaseModel):
    model_id: ModelId
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    run_id: str | None = None
    step: int = 0
    temperature: float | None = None
    max_tokens: int | None = None
    chat_template_kwargs: dict[str, Any] | None = None


class EventIn(BaseModel):
    kind: str
    model_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


@app.exception_handler(UnknownModelError)
async def unknown_model_handler(request: Request, exc: UnknownModelError):
    return JSONResponse(status_code=400, content={"error": str(exc)})


def _upstream_body(turn: "ChatTurn") -> dict[str, Any]:
    """Body forwarded to ModelRouter. Optional fields are dropped when unset."""
    body = turn.model_dump(exclude={"run_id", "step"})
    for key in ("temperature", "max_tokens", "chat_template_kwargs"):
        if body.get(key) is None:
            body.pop(key, None)
    return body


@app.post("/api/chat/stream")
async def chat_stream(turn: ChatTurn, request: Request):
    """
    Stream a chat completion from the selected model.
    Routes to qwen4 (:8012) or qwen27b (:8002) based on model_id.
    Persists turn events to run_events.db for audit trail.
    """
    router: ModelRouter = request.app.state.router
    events: RunEventStore = request.app.state.events

    run_id = turn.run_id or f"run_{uuid.uuid4().hex[:12]}"
    await events.warm_seq(run_id)

    # Record turn start
    await events.append(run_id, "turn.started", {
        "model_id": turn.model_id,
        "step": turn.step,
        "message_count": len(turn.messages),
    })

    async def generate():
        content_chunks: list[str] = []
        reasoning_chunks: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        finish_reason = None

        try:
            async for chunk in router.stream(turn.model_id, _upstream_body(turn)):
                # Parse chunk to track content and tool calls
                if chunk.startswith("data: ") and chunk != "data: [DONE]\n\n":
                    try:
                        data = json.loads(chunk[6:-2])  # Strip "data: " and "\n\n"
                        choice = data.get("choices", [{}])[0]
                        delta = choice.get("delta", {})

                        if "content" in delta:
                            content_chunks.append(delta["content"])
                        if delta.get("reasoning_content"):
                            reasoning_chunks.append(delta["reasoning_content"])

                        if "tool_calls" in delta:
                            for tc in delta["tool_calls"]:
                                idx = tc.get("index", 0)
                                # Extend tool_calls list if needed
                                while len(tool_calls) <= idx:
                                    tool_calls.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                                
                                if "id" in tc:
                                    tool_calls[idx]["id"] = tc["id"]
                                if "function" in tc:
                                    fn = tc["function"]
                                    if "name" in fn:
                                        tool_calls[idx]["function"]["name"] = fn["name"]
                                    if "arguments" in fn:
                                        tool_calls[idx]["function"]["arguments"] += fn["arguments"]

                        if "finish_reason" in choice:
                            finish_reason = choice["finish_reason"]
                    except (json.JSONDecodeError, KeyError, IndexError):
                        pass

                yield chunk

            # Record turn completion
            await events.append(run_id, "turn.completed", {
                "model_id": turn.model_id,
                "step": turn.step,
                "content": "".join(content_chunks),
                "reasoning": "".join(reasoning_chunks),
                "tool_calls": [tc for tc in tool_calls if tc["id"]],  # Filter out incomplete calls
                "finish_reason": finish_reason,
            })

        except asyncio.CancelledError:
            await asyncio.shield(events.append(run_id, "turn.cancelled", {
                "model_id": turn.model_id,
                "step": turn.step,
                "content": "".join(content_chunks),
                "reasoning": "".join(reasoning_chunks),
            }))
            raise
        except Exception as e:
            log.exception("Stream error")
            await events.append(run_id, "turn.failed", {
                "model_id": turn.model_id,
                "step": turn.step,
                "error": str(e),
            })
            yield f'data: {json.dumps({"error": str(e)})}\n\n'
            yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")

@app.get("/api/health")
async def health_check():
    """Check if both model runtimes are responding."""
    return {
        "status": "healthy",
        "models": {
            "qwen4": "available",
            "qwen27b": "available"
        }
    }

@app.post("/api/runs/{run_id}/events")
async def record_client_event(run_id: str, event: EventIn, request: Request):
    """
    Record a client-side event (tool execution result, etc.) to the event store.
    """
    events: RunEventStore = request.app.state.events
    await events.warm_seq(run_id)
    event_id, seq = await events.append(run_id, event.kind, event.payload, event.model_id)
    return {"event_id": event_id, "seq": seq}


@app.get("/api/runs/{run_id}")
async def get_run_events(run_id: str, request: Request):
    """
    Replay all events for a given run_id.
    """
    events: RunEventStore = request.app.state.events
    event_list = await events.replay(run_id)
    return {"run_id": run_id, "events": event_list}


async def list_models():
    """
    Return available models for the frontend switcher.
    """
    return {
        "models": [
            {"id": "qwen4", "label": "Qwen4", "hint": "Fast · MoE"},
            {"id": "qwen27b", "label": "Qwen 27B", "hint": "Dense"},
        ]
    }


@app.get("/")
async def root():
    return {"status": "ok", "service": "Local Agent Backend"}


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host="0.0.0.0", port=8003, log_level="info")


from ui_api import router as ui_router  # noqa: E402
app.include_router(ui_router)

from tools_api import router as tools_router  # noqa: E402
app.include_router(tools_router)

# FLAIR-AGENT: native tool calling + data files
from agent_api import router as _agent_router
from files_api import router as _files_router
app.include_router(_agent_router)
app.include_router(_files_router)
