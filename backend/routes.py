"""
routes.py — all HTTP endpoints
"""
import asyncio as _asyncio
import json
import threading as _threading
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import requests
import uuid

from lib import (
    VLLM_URL,
    MODEL,
    get_db,
    now,
    create_conversation,
    save_message,
    classify_effort,
    _EFFORT_BUNDLES,
    _next_effort,
    ChatRequest,
    AGENT_MAX_TOOL_CALLS,
    AGENT_MAX_WALL_S,
)
from agent import (
    AgentStartRequest, _db_create_run, _db_update_run, _RUN_QUEUES, _RUN_QUEUES_LOCK, _RUN_SYNC_QUEUES, _agent_worker, _emit, _sse, _sync_stream_run,
)


def _summary_watcher(conv_id, run_id_):
    """After the worker finishes, run summarization if enough messages accumulated."""
    import time as _time
    import threading as _thr
    from lib import get_db as _gdb, tool_memory_summarize as _summ

    def _job():
        for _ in range(360):  # poll for up to 6 hours
            _time.sleep(60)
            try:
                conn = _gdb()
                row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id_,)).fetchone()
                conn.close()
                if row and row["status"] in ("done", "failed", "cancelled"):
                    _summ(conv_id)
                    return
            except Exception:
                return

    _thr.Thread(target=_job, daemon=True).start()


router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/conversations")
def get_conversations():
    """Return conversations with at least one assistant reply, sorted by last activity."""
    conn = get_db()
    rows = conn.execute(
        """
        SELECT
            c.id,
            c.title,
            c.created_at,
            MAX(m.created_at) AS last_message_at,
            COUNT(m.id) AS message_count
        FROM conversations c
        JOIN messages m ON m.conversation_id = c.id
        WHERE EXISTS (
            SELECT 1 FROM messages m2
            WHERE m2.conversation_id = c.id
              AND m2.role = 'assistant'
              AND m2.content IS NOT NULL
              AND m2.content != ''
        )
        GROUP BY c.id
        ORDER BY last_message_at DESC
        """
    ).fetchall()
    conn.close()
    return {"conversations": [dict(row) for row in rows]}


@router.post("/conversations/cleanup")
def cleanup_conversations():
    """Delete conversations that have no assistant reply. Destructive."""
    conn = get_db()
    cur = conn.execute("""
        DELETE FROM conversations
        WHERE id NOT IN (
            SELECT DISTINCT conversation_id FROM messages
            WHERE role = 'assistant' AND content IS NOT NULL AND content != ''
        )
    """)
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    return {"deleted": deleted}


@router.get("/conversations/{conversation_id}/tool_calls")
def conversation_tool_calls(conversation_id: int):
    """
    Return all tool calls (with paired results) for every run in this
    conversation, in order. Used by the frontend to rebuild the tool
    trace + inline attachments after a page reload.
    """
    import json as _j

    conn = get_db()
    runs = conn.execute(
        "SELECT id FROM runs WHERE conversation_id = ? ORDER BY created_at ASC",
        (conversation_id,),
    ).fetchall()

    all_calls = []
    for r in runs:
        evs = conn.execute(
            "SELECT kind, payload_json FROM run_events "
            "WHERE run_id = ? ORDER BY seq ASC",
            (r["id"],),
        ).fetchall()
        pending = []
        for e in evs:
            try:
                payload = _j.loads(e["payload_json"])
            except Exception:
                continue
            if e["kind"] == "tool_call":
                pending.append({
                    "name": payload.get("name"),
                    "args": payload.get("args") or {},
                    "result": None,
                    "ok": None,
                })
            elif e["kind"] == "tool_result":
                for tc in reversed(pending):
                    if tc["name"] == payload.get("name") and tc["result"] is None:
                        tc["result"] = payload.get("result")
                        tc["ok"] = payload.get("ok")
                        break
        all_calls.extend(pending)
    conn.close()

    return {"ok": True, "tool_calls": all_calls}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int):
    conn = get_db()
    conversation = conn.execute(
        "SELECT id, title, created_at FROM conversations WHERE id = ?",
        (conversation_id,),
    ).fetchone()

    if conversation is None:
        conn.close()
        return {"error": "Conversation not found"}

    messages = conn.execute(
        """
        SELECT id, role, content, reasoning, created_at
        FROM messages
        WHERE conversation_id = ?
        ORDER BY id ASC
        """,
        (conversation_id,),
    ).fetchall()
    conn.close()
    return {
        "conversation": dict(conversation),
        "messages": [dict(row) for row in messages],
    }


from lib import READ_JAILS, WRITE_JAIL, _resolve_within, _classify, MAX_TEXT_BYTES
from fastapi import Body


@router.post("/preview/read")
def preview_read(payload: dict = Body(...)):
    """Read a file for the preview pane."""
    path = payload.get("path")
    if not path:
        return {"ok": False, "error": "path required"}
    p = _resolve_within(path, READ_JAILS)
    if p is None:
        return {"ok": False, "error": "path not allowed"}
    if not p.is_file():
        return {"ok": False, "error": "not a file"}
    kind = _classify(p)
    if kind == "binary_deny":
        return {"ok": False, "error": "binary file refused"}
    if kind == "image":
        # return a data URL for images
        import base64, mimetypes
        raw = p.read_bytes()
        mime = mimetypes.guess_type(str(p))[0] or "image/png"
        return {
            "ok": True,
            "path": str(p),
            "kind": "image",
            "text": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii"),
        }
    with open(p, "rb") as f:
        raw = f.read(MAX_TEXT_BYTES)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    return {"ok": True, "path": str(p), "kind": "text", "text": text}


@router.post("/preview/save")
def preview_save(payload: dict = Body(...)):
    """Write edited content back to disk. Only allows ~/project top-level files."""
    path = payload.get("path")
    content = payload.get("content", "")
    if not path:
        return {"ok": False, "error": "path required"}
    # Reuse the write jail
    import lib as _lib
    p = _lib._resolve_write(path, "preview_edit")
    if p is None:
        return {"ok": False, "error": "write not allowed at this path"}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(p), "bytes": len(content)}


class EditMessageRequest(BaseModel):
    conversation_id: int
    message_id: int
    new_content: str


@router.post("/chat/edit")
def chat_edit(request: EditMessageRequest):
    """
    Edit a user message in place. Deletes all messages after it.
    Returns the trimmed conversation so the frontend can reload it.
    """
    conn = get_db()

    msg = conn.execute(
        "SELECT id, role FROM messages WHERE id = ? AND conversation_id = ?",
        (request.message_id, request.conversation_id),
    ).fetchone()
    if not msg:
        conn.close()
        return {"ok": False, "error": "message not found"}
    if msg["role"] != "user":
        conn.close()
        return {"ok": False, "error": "only user messages can be edited"}

    conn.execute(
        "UPDATE messages SET content = ? WHERE id = ?",
        (request.new_content, request.message_id),
    )
    deleted = conn.execute(
        "DELETE FROM messages WHERE conversation_id = ? AND id > ?",
        (request.conversation_id, request.message_id),
    ).rowcount
    conn.commit()

    rows = conn.execute(
        "SELECT id, role, content, reasoning, created_at "
        "FROM messages WHERE conversation_id = ? ORDER BY id ASC",
        (request.conversation_id,),
    ).fetchall()
    conn.close()

    return {
        "ok": True,
        "conversation_id": request.conversation_id,
        "deleted_after": deleted,
        "messages": [dict(r) for r in rows],
    }


@router.post("/chat")
def chat(request: ChatRequest):

    # ── Conversation bootstrap ────────────────────────────────
    conversation_id = request.conversation_id

    if conversation_id is None:
        first_user_message = next(
            (m["content"] for m in request.messages if m.get("role") == "user"),
            "New Chat",
        )
        conversation_id = create_conversation(first_user_message[:60])

    # ── Persist latest user message ───────────────────────────
    user_messages = [m for m in request.messages if m.get("role") == "user"]
    if user_messages:
        save_message(
            conversation_id,
            "user",
            user_messages[-1].get("content", ""),
        )

    # ── Resolve effort ────────────────────────────────────────
    if request.effort.lower() == "auto":
        bundle = classify_effort(request.messages)
    else:
        wanted = request.effort.lower()
        if wanted not in _EFFORT_BUNDLES:
            wanted = "medium"
        bundle = dict(_EFFORT_BUNDLES[wanted])
        bundle["effort"] = wanted
        bundle["reason"] = "user override"
        bundle["prompt_tokens"] = 0

    # ── Build vLLM payload ────────────────────────────────────
    def build_payload(b):
        payload = {
            "model": MODEL,
            "messages": request.messages,
            "temperature": b["temperature"],
            "top_p": b["top_p"],
            "top_k": b["top_k"],
            "max_tokens": b["max_tokens"],
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {
                "enable_thinking": b["enable_thinking"],
            },
        }
        # Only pass reasoning_effort when thinking is on. Passing it
        # with enable_thinking=False is harmless but noisy in logs.
        if b["enable_thinking"] and b["reasoning_effort"]:
            payload["chat_template_kwargs"]["reasoning_effort"] = b["reasoning_effort"]
        if b["min_p"] > 0:
            payload["min_p"] = b["min_p"]
        if b["repetition_penalty"] != 1.0:
            payload["repetition_penalty"] = b["repetition_penalty"]
        return payload
    

        # ── Agent mode branch ────────────────────────────────────
    # Auto-upgrade: plot/visualization intent, or auto-web — force agent mode
    _auto_agent = False
    if not getattr(request, "agent", False):
        _last = ""
        for _m in reversed(request.messages):
            if isinstance(_m, dict) and _m.get("role") == "user":
                _last = str(_m.get("content", "")).lower()
                break
        _plot_markers = ("graph", "chart", "plot", "visuali", "draw",
                         "render", "histogram", "scatter", "bar chart",
                         "pie chart", "diagram")
        if any(m in _last for m in _plot_markers):
            _auto_agent = True

    if getattr(request, "agent", False) or _auto_agent:
        # Persistent agent mode: spawn worker thread, stream from run events.
        # Survives browser disconnects; refresh re-attaches via /runs/<id>/stream.
        run_id = uuid.uuid4().hex[:12]
        goal = ""
        for m in reversed(request.messages):
            if m.get("role") == "user":
                goal = m.get("content", "")
                break

        _db_create_run(run_id, conversation_id, goal,
                       bundle["effort"], AGENT_MAX_TOOL_CALLS)

        _web = bool(getattr(request, "web", False))
        t = _threading.Thread(
            target=_agent_worker,
            args=(run_id, conversation_id, request.messages, bundle,
                  AGENT_MAX_TOOL_CALLS, AGENT_MAX_WALL_S, _web),
            daemon=True,
        )
        t.start()
        _summary_watcher(conversation_id, run_id)

        return StreamingResponse(
            _sync_stream_run(run_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )
    # ── Streaming generator ───────────────────────────────────
    def generate():

        # Emit conversation id FIRST so the frontend can bind
        # immediately, without waiting for the stream to end.
        conv_payload = {"conversation_id": conversation_id}
        yield (
            "event: conversation\n"
            f"data: {json.dumps(conv_payload)}\n\n"
        )

        # Emit the resolved effort bundle so the UI can display it.
        budget_payload = {
            "effort": bundle["effort"],
            "reason": bundle["reason"],
            "prompt_tokens": bundle["prompt_tokens"],
            "max_tokens": bundle["max_tokens"],
            "escalated": False,
        }
        yield ("event: budget\n"
               f"data: {json.dumps(budget_payload)}\n\n")

        # ── Attempt loop: allow one escalation on length ──────
        current_bundle = bundle
        attempts_remaining = 1
        all_usage = []

        while True:
            payload = build_payload(current_bundle)

            response = requests.post(
                VLLM_URL,
                json=payload,
                stream=True,
                timeout=900,
            )
            response.raise_for_status()

            assistant_content = []
            assistant_reasoning = []
            finish_reason = None
            usage_chunk = None

            try:
                for line in response.iter_lines():
                    if not line:
                        continue
                    if not line.startswith(b"data: "):
                        continue

                    data = line[6:]
                    if data == b"[DONE]":
                        break

                    chunk = json.loads(data)

                    if chunk.get("usage"):
                        usage_chunk = chunk["usage"]
                        continue

                    if not chunk.get("choices"):
                        continue

                    choice = chunk["choices"][0]
                    delta = choice.get("delta", {})
                    fr = choice.get("finish_reason")
                    if fr:
                        finish_reason = fr

                    if delta.get("reasoning"):
                        r = delta["reasoning"]
                        assistant_reasoning.append(r)
                        reasoning_payload = {"reasoning": r}
                        yield (
                            "event: reasoning\n"
                            f"data: {json.dumps(reasoning_payload)}\n\n"
                        )

                    if delta.get("content"):
                        c = delta["content"]
                        assistant_content.append(c)
                        token_payload = {"content": c}
                        yield (
                            "event: token\n"
                            f"data: {json.dumps(token_payload)}\n\n"
                        )
            finally:
                response.close()

            if usage_chunk:
                all_usage.append(usage_chunk)

            # ── Escalation check ─────────────────────────────
            # If the model hit the token ceiling and we still
            # have an escalation left, retry one tier up.
            if (
                finish_reason == "length"
                and attempts_remaining > 0
                and _next_effort(current_bundle["effort"]) is not None
            ):
                next_effort = _next_effort(current_bundle["effort"])
                next_bundle = dict(_EFFORT_BUNDLES[next_effort])
                next_bundle["effort"] = next_effort
                next_bundle["reason"] = (
                    f"escalated from {current_bundle['effort']} "
                    f"(hit max_tokens)"
                )
                next_bundle["prompt_tokens"] = current_bundle["prompt_tokens"]

                # Tell frontend to discard the truncated attempt-1 output
                yield "event: reset\ndata: {}\n\n"

                esc_payload = {
                    "effort": next_effort,
                    "reason": next_bundle["reason"],
                    "prompt_tokens": next_bundle["prompt_tokens"],
                    "max_tokens": next_bundle["max_tokens"],
                    "escalated": True,
                    "from": current_bundle["effort"],
                }
                yield (
                    "event: budget\n"
                    f"data: {json.dumps(esc_payload)}\n\n"
                )
                current_bundle = next_bundle
                attempts_remaining -= 1
                continue

            # ── Done ─────────────────────────────────────────
            if all_usage:
                agg = {
                    "prompt_tokens": all_usage[-1].get("prompt_tokens", 0),
                    "completion_tokens": sum(
                        u.get("completion_tokens", 0) for u in all_usage
                    ),
                    "total_tokens": sum(
                        u.get("total_tokens", 0) for u in all_usage
                    ),
                    "attempts": len(all_usage),
                }
                yield (
                    "event: usage\n"
                    f"data: {json.dumps(agg)}\n\n"
                )

            save_message(
                conversation_id,
                "assistant",
                "".join(assistant_content),
                "".join(assistant_reasoning) or None,
            )

            yield "event: done\ndata: {}\n\n"
            break

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )

# ═════════════════════════════════════════════════════════════
# PHASE 2 — TOOL LAYER
# ═════════════════════════════════════════════════════════════
#
# Everything below is the agent's *entire* capability surface.
# No bash. No network. No subprocess except py.run, which is
# jailed to runs/<run_id>/ and CUDA-disabled by default.
#
# All tools return dicts. All tools are safe to call in any order.
# All tools enforce their own jail — the prompt is never trusted.

# ── Jails ────────────────────────────────────────────────────


@router.post("/agent/start")
def agent_start(request: AgentStartRequest):
    conversation_id = request.conversation_id
    if conversation_id is None:
        first = next((m["content"] for m in request.messages
                      if m.get("role") == "user"), "Agent run")
        conversation_id = create_conversation(first[:60])

    user_msgs = [m for m in request.messages if m.get("role") == "user"]
    if user_msgs:
        save_message(conversation_id, "user", user_msgs[-1].get("content", ""))

    if request.effort.lower() == "auto":
        bundle = classify_effort(request.messages)
    else:
        wanted = request.effort.lower()
        if wanted not in _EFFORT_BUNDLES:
            wanted = "medium"
        bundle = dict(_EFFORT_BUNDLES[wanted])
        bundle["effort"] = wanted
        bundle["reason"] = "user override"
        bundle["prompt_tokens"] = 0

    run_id = uuid.uuid4().hex[:12]
    goal = next((m["content"] for m in request.messages
                 if m.get("role") == "user"), "")

    _db_create_run(run_id, conversation_id, goal, bundle["effort"],
                   request.max_tool_calls)

    _web = bool(getattr(request, "web", False))
    t = _threading.Thread(
        target=_agent_worker,
        args=(run_id, conversation_id, request.messages, bundle,
              request.max_tool_calls, request.max_wall_s, _web),
        daemon=True,
    )
    t.start()
    return {"run_id": run_id, "conversation_id": conversation_id}


@router.get("/runs")
def list_runs():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, conversation_id, goal, status, created_at, updated_at, effort, tool_calls_made, max_tool_calls FROM runs ORDER BY created_at DESC LIMIT 200"
    ).fetchall()
    conn.close()
    return {"runs": [dict(r) for r in rows]}


@router.get("/runs/{run_id}")
def get_run(run_id: str):
    conn = get_db()
    run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        conn.close()
        return {"error": "run not found"}
    events = conn.execute(
        "SELECT seq, kind, payload_json, created_at FROM run_events WHERE run_id = ? ORDER BY seq ASC",
        (run_id,),
    ).fetchall()
    conn.close()
    return {
        "run": dict(run),
        "events": [
            {"seq": e["seq"], "kind": e["kind"],
             "payload": json.loads(e["payload_json"]),
             "created_at": e["created_at"]}
            for e in events
        ],
    }


@router.get("/runs/{run_id}/stream")
async def stream_run(run_id: str):
    from fastapi.responses import StreamingResponse as _SR

    async def event_gen():
        conn = get_db()
        hist = conn.execute(
            "SELECT seq, kind, payload_json FROM run_events WHERE run_id = ? ORDER BY seq ASC",
            (run_id,),
        ).fetchall()
        conn.close()

        for e in hist:
            yield _sse(e["kind"], json.loads(e["payload_json"]))

        q = _asyncio.Queue()
        try:
            q._loop = _asyncio.get_event_loop()
        except Exception:
            pass
        with _RUN_QUEUES_LOCK:
            _RUN_QUEUES[run_id] = q

        try:
            conn = get_db()
            sr = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            conn.close()
            if sr and sr["status"] != "running":
                return
            while True:
                try:
                    kind, payload = await _asyncio.wait_for(q.get(), timeout=30)
                except _asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield _sse(kind, payload)
                if kind == "done":
                    return
        finally:
            with _RUN_QUEUES_LOCK:
                _RUN_QUEUES.pop(run_id, None)

    return _SR(event_gen(), media_type="text/event-stream",
               headers={"Cache-Control": "no-cache", "Connection": "keep-alive"})


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    _db_update_run(run_id, status="cancelled")
    _emit(run_id, "phase", {"phase": "cancelled"})
    _emit(run_id, "done", {})
    return {"ok": True}
