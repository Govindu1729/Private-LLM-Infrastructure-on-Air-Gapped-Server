"""
agent.py — agent worker loop, run persistence, event queues
"""
import asyncio as _asyncio
import json
import queue as _queue
import threading as _threading
import time as _time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests
from pydantic import BaseModel

from lib import (
    VLLM_URL, MODEL, DB_PATH, DATA_DIR, RUNS_DIR, WRITE_JAIL,
    get_db, now, save_message, create_conversation,
    TOOLS, TOOL_SCHEMAS, AGENT_MAX_TOOL_CALLS, AGENT_MAX_WALL_S,
    _parse_tool_calls, _dispatch_tool,
)

# ── Run event registries ──
_RUN_QUEUES: dict = {}
_RUN_SYNC_QUEUES: dict = {}
_RUN_QUEUES_LOCK = _threading.Lock()

AGENT_SYSTEM_PROMPT = """You are a privacy-auditing agent running on an air-gapped server. You can read the user's notebooks, plots, and experiment outputs under /home/govindu.srimaan/project/ and /data/govindu.srimaan/summer-project/. You can write ONLY inside your current run's sandbox under /data/govindu.srimaan/summer-project/agent/runs/<run_id>/.

Call tools by emitting exactly this XML, with no suffix:

<tool_call>
<function=TOOL_NAME>
<parameter=ARG_NAME>
value
</parameter>
</function>
</tool_call>

Rules:
- Read before you write. Inspect the notebooks and audit_results first.
- You MAY write to ~/project top-level files (.ipynb, .py, .md, .json, .png) using fs.write_text. Use relative paths to write into your run dir instead.
- WRITES to ~/project/data/, ~/project/experiments/, ~/project/project/, and any .pt/.pth/.safetensors file are strictly forbidden and will be refused.
- Before overwriting any notebook, prefer writing a new file next to it (e.g. "12Sep_FirstDraft.v2.ipynb").
- Never invent file paths. Use fs.tree / fs.list to find them.

NEVER WRITE PLOT CODE AS TEXT:

If the user asks for a plot, chart, graph, or visualization, DO NOT write
matplotlib/plotly code in your response body. Emit a py.run_code tool call
with the code inside the "code" parameter.

WRONG (the user sees text, no image): a markdown code block with python
showing import matplotlib and plt.plot(...). The user cannot see the plot.

RIGHT (the plot appears inline): emit a <tool_call> block with function=py.run_code
and the plotting code inside the <parameter=code> tags, ending with plt.show().

Same rule for HTML: don't paste HTML into the response. Write it with
fs.write_text so the frontend can render it inline.

HARD LIMITS — enforce these:
- Interactive HTML: 100 lines max. No @font-face, no web fonts, no
  keyframe animations unless explicitly requested. Use system fonts
  (system-ui, monospace). Single canvas + sliders is the target.
- matplotlib code: 30 lines max. If you need more, produce a simpler
  plot first, then offer to extend it.
- Never repeat the same code twice. Never write an explanation longer
  than 3 sentences.
- If the task looks like it will take >150 lines of output, split it
  into multiple turns. Say "I'll start with the core, then extend."
- Prefer building from simpler primitives: if the user asks for
  "oscilloscope with phase ring and drag to shift", build "canvas +
  3 sliders" first, and only add the ring if they ask again.

Keep interactive HTML under 150 lines. A working visualization does not
need 400 lines of decorative CSS or 3 font imports. Prioritize function
over form: canvas + plot + 2-3 sliders is enough. If the user asks for
more decoration, add it in a follow-up turn.

Keep matplotlib code under 40 lines.

- When you have enough information, answer in plain markdown without a tool call."""


_RUN_QUEUES_LOCK = _threading.Lock()
_RUN_SEQ: dict = {}


_RUN_SEQ_LOCK = _threading.Lock()


def _db_create_run(run_id, conversation_id, goal, effort, max_tool_calls):
    conn = get_db()
    conn.execute(
        "INSERT INTO runs (id, conversation_id, goal, status, created_at, updated_at, effort, max_tool_calls, tool_calls_made) VALUES (?, ?, ?, 'running', ?, ?, ?, ?, 0)",
        (run_id, conversation_id, goal, now(), now(), effort, max_tool_calls),
    )
    conn.commit()
    conn.close()


def _db_update_run(run_id, **fields):
    if not fields:
        return
    keys = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [now(), run_id]
    conn = get_db()
    conn.execute(f"UPDATE runs SET {keys}, updated_at = ? WHERE id = ?", vals)
    conn.commit()
    conn.close()


def _next_seq(run_id):
    with _RUN_SEQ_LOCK:
        n = _RUN_SEQ.get(run_id, 0) + 1
        _RUN_SEQ[run_id] = n
        return n


def _db_append_event(run_id, kind, payload):
    seq = _next_seq(run_id)
    conn = get_db()
    conn.execute(
        "INSERT INTO run_events (run_id, seq, kind, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (run_id, seq, kind, json.dumps(payload), now()),
    )
    conn.commit()
    conn.close()


def _emit(run_id, kind, payload):
    _db_append_event(run_id, kind, payload)
    with _RUN_QUEUES_LOCK:
        aq = _RUN_QUEUES.get(run_id)
        sq = _RUN_SYNC_QUEUES.get(run_id)
    if aq is not None:
        try:
            loop = aq._loop
            loop.call_soon_threadsafe(aq.put_nowait, (kind, payload))
        except Exception:
            pass
    if sq is not None:
        try:
            sq.put_nowait((kind, payload))
        except Exception:
            pass


def _sse(kind, payload):
    return f"event: {kind}\ndata: {json.dumps(payload)}\n\n"


def _agent_worker(run_id, conversation_id, request_messages, bundle,
                  max_tool_calls, max_wall_s, web_mode=False):
    import time as _time

    run_dir = WRITE_JAIL / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    _emit(run_id, "conversation", {"conversation_id": conversation_id})
    _emit(run_id, "run_started", {"run_id": run_id, "dir": str(run_dir)})
    _emit(run_id, "budget", {
        "effort": bundle["effort"],
        "reason": bundle["reason"],
        "max_tokens": bundle["max_tokens"],
        "escalated": False,
    })

    _base_sys = AGENT_SYSTEM_PROMPT
    if web_mode:
        _base_sys = _base_sys + (
            "\n\nWEB MODE IS FORCED ON. For EVERY question, attempt web.search "
            "first, then web.fetch on the top result, then answer from the "
            "fetched content. Never say 'I cannot access the web'."
        )
    else:
        _base_sys = _base_sys + (
            "\n\nWEB SEARCH IS AVAILABLE. For time-sensitive questions "
            "(weather, prices, news, sports, current events, live data, "
            "anything that changes over time), call web.search and then "
            "web.fetch to read the top result before answering. Do NOT use "
            "web.search for general knowledge questions that don't change "
            "over time."
        )
    # Load persistent memory and append to the system prompt
    try:
        from lib import _memory_context
        _mem = _memory_context()
        if _mem:
            _base_sys = _base_sys + "\n\n" + _mem
    except Exception:
        pass

    messages = [{"role": "system", "content": _base_sys}]

    messages.extend(request_messages)

    tool_calls_made = 0
    turns_without_tool = 0
    _agent_worker._retried_empty = False
    _agent_worker._reasoning_nudges = 0
    recent_tool_signatures = []
    consecutive_failures = 0
    last_tool_result = None
    _agent_worker._nudged_this_call = False
    deadline = _time.time() + max_wall_s

    try:
        total_turns = 0
        while True:
            total_turns += 1
            if total_turns > 40:
                _emit(run_id, "token", {"content": "(agent stopped: turn cap of 40)"})
                save_message(conversation_id, "assistant", "(agent stopped: turn cap of 40)", None)
                _db_update_run(run_id, status="done",
                               final_answer="(agent stopped: turn cap of 40)",
                               tool_calls_made=tool_calls_made,
                               stop_reason="turn_cap")
                _emit(run_id, "done", {})
                break

            if _time.time() > deadline:
                _emit(run_id, "phase", {"phase": "timeout"})
                _db_update_run(run_id, status="failed", error="wall clock exceeded")
                _emit(run_id, "done", {})
                break

            vllm_tools = [
                {"type": "function", "function": {
                    "name": s["name"],
                    "description": s["description"],
                    "parameters": s.get("parameters", {}),
                }} for s in TOOL_SCHEMAS
            ]
            payload = {
                "model": MODEL,
                "messages": messages,
                "temperature": bundle["temperature"],
                "top_p": bundle["top_p"],
                "max_tokens": bundle["max_tokens"],
                "stream": True,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            # Always provide tools so the model can keep calling them
            # across turns. It stops calling when it has an answer.
            payload["tools"] = vllm_tools
            payload["tool_choice"] = "auto"

            # DEBUG — dump the payload on the FIRST failing call
            try:
                resp = requests.post(VLLM_URL, json=payload, stream=True, timeout=3600)
                resp.raise_for_status()
            except requests.exceptions.HTTPError as e:
                import os as _os
                dump_path = f"/tmp/vllm_payload_fail_{run_id}.json"
                with open(dump_path, "w") as f:
                    json.dump(payload, f, indent=2, default=str)
                print(f"[agent] 400 payload dumped to {dump_path}", file=__import__('sys').stderr)
                raise

            assistant_text_parts = []
            reasoning_parts = []
            tool_calls_acc = {}

            finish_reason = None
            try:
                for line in resp.iter_lines():
                    if not line or not line.startswith(b"data: "):
                        continue
                    data = line[6:]
                    if data == b"[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("usage"):
                        _emit(run_id, "usage", chunk["usage"])
                        continue
                    if not chunk.get("choices"):
                        continue
                    choice = chunk["choices"][0]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                    delta = choice.get("delta", {})
                    if delta.get("reasoning"):
                        r = delta["reasoning"]
                        reasoning_parts.append(r)
                        _emit(run_id, "reasoning", {"reasoning": r})
                    if delta.get("content"):
                        c = delta["content"]
                        assistant_text_parts.append(c)
                        _emit(run_id, "token", {"content": c})
                    if delta.get("tool_calls"):
                        for tc in delta["tool_calls"]:
                            idx = tc.get("index", 0)
                            slot = tool_calls_acc.setdefault(
                                idx, {"id": None, "name": None, "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
            finally:
                resp.close()

            assistant_text = "".join(assistant_text_parts)

            if tool_calls_acc and not _parse_tool_calls(assistant_text):
                synthetic = []
                for idx in sorted(tool_calls_acc):
                    tc = tool_calls_acc[idx]
                    if not tc.get("name"):
                        continue
                    try:
                        args = json.loads(tc["arguments"]) if tc["arguments"] else {}
                    except Exception:
                        args = {}
                    params = "\n".join(
                        f"<parameter={k}>\n{v}\n</parameter>" for k, v in args.items())
                    synthetic.append(
                        f"<tool_call>\n<function={tc['name']}>\n{params}\n</function>\n</tool_call>")
                if synthetic:
                    assistant_text = "\n".join(synthetic)

            import re as _re
            has_xml = "<tool_call>" in assistant_text
            cleaned_text = _re.sub(
                r"<tool_call>.*?</tool_call>", "",
                assistant_text, flags=_re.DOTALL,
            ).strip()

            calls = _parse_tool_calls(assistant_text)
            # Truncated HTML/code dump detector: the model opened a code
            # fence or a full HTML document but never closed it. Force a
            # continuation with an appended write.
            if not calls:
                import re as _re
                _has_open_fence = assistant_text.count("```") % 2 == 1
                _has_html_start = ("<!DOCTYPE" in assistant_text or
                                   "<html" in assistant_text or
                                   "<!doctype" in assistant_text.lower())
                _looks_truncated = (
                    (_has_open_fence and _has_html_start) or
                    (_has_html_start and len(assistant_text) > 2500)
                )
                if _looks_truncated:
                    # Extract the HTML portion from <!DOCTYPE onward
                    _html_start = assistant_text.lower().find("<!doctype")
                    if _html_start < 0:
                        _html_start = assistant_text.lower().find("<html")
                    if _html_start >= 0:
                        _partial_html = assistant_text[_html_start:]
                        _emit(run_id, "phase",
                              {"phase": "continue_truncated_html"})
                        # Nudge the model to split the write
                        messages.append({"role": "assistant",
                                         "content": assistant_text})
                        messages.append({"role": "user",
                                         "content": (
                                             "Your HTML was cut off. Do NOT "
                                             "re-paste it in full. Instead: "
                                             "(1) call fs.write_text with just the "
                                             "opening <head> through the first half, "
                                             "(2) then fs.append_text with the rest. "
                                             "Keep each part under 1500 tokens. "
                                             "If the whole thing is over 150 lines, "
                                             "make it simpler first."
                                         )})
                        continue

            # Auto-wrap: if the model wrote a fenced code block but no
            # tool call, and the block is clearly HTML or matplotlib,
            # synthesize a tool call. This bypasses the model's tendency
            # to dump code as text.
            if not calls:
                import re as _re
                _blocks = _re.findall(r"```(\w*)\n([\s\S]*?)```", assistant_text)
                if _blocks:
                    _lang, _code = _blocks[-1]
                    _lang_l = (_lang or "").lower()
                    _is_html = ("html" in _lang_l or
                                _code.lstrip().startswith("<!DOCTYPE") or
                                _code.lstrip().startswith("<html") or
                                ("<canvas" in _code and "<script" in _code))
                    _is_plot = ("python" in _lang_l and
                                ("matplotlib" in _code or "plt." in _code) and
                                len(_code) < 3500)
                    if _is_html or _is_plot:
                        _ext = "html" if _is_html else "py"
                        _slug = "snippet"
                        # Try to derive a name from the user's last message
                        try:
                            _last_user = next(
                                (m.get("content","") for m in reversed(messages)
                                 if m.get("role") == "user" and isinstance(m.get("content"), str)),
                                ""
                            )[:40]
                            _slug = _re.sub(r"[^a-zA-Z0-9]+", "_", _last_user).strip("_") or "snippet"
                        except Exception:
                            pass
                        _target = f"/home/govindu.srimaan/project/{_slug}.{_ext}"
                        if _is_plot:
                            calls = [{
                                "name": "py.run_code",
                                "args": {"code": _code},
                            }]
                        else:
                            calls = [{
                                "name": "fs.write_text",
                                "args": {"path": _target, "content": _code},
                            }]
                        _emit(run_id, "phase",
                              {"phase": f"auto-wrapped {calls[0]['name']}"})

            # Reasoning-flavored rejection: if the model wrote planning
            # text with no tool call and no completion marker, force it
            # back to work.
            _head = assistant_text.strip().lower()[:80]
            _reasoning_starts = (
                "the user wants", "the user is asking", "i need to",
                "i'll ", "let me ", "first, i", "to answer this",
                "i should ", "my task is",
            )
            _looks_like_planning = any(_head.startswith(s) for s in _reasoning_starts)
            _nudges = getattr(_agent_worker, "_reasoning_nudges", 0)

            if (not calls
                    and _looks_like_planning
                    and _nudges < 2):
                _agent_worker._reasoning_nudges = _nudges + 1
                messages.append({"role": "assistant", "content": assistant_text})
                messages.append({"role": "user",
                                 "content": "Do not narrate. Emit a tool call NOW, "
                                            "or if truly done, start your reply with "
                                            "<task_complete>."})
                _emit(run_id, "phase", {"phase": "reject_planning"})
                continue

            # Empty-args retry: if the parsed tool calls have no args,
            # the model probably ran out of tokens mid-call. Double the
            # budget and retry once.
            if (calls and all(not c.get("args") for c in calls)
                    and getattr(_agent_worker, "_retried_empty", False) is False):
                _agent_worker._retried_empty = True
                bundle["max_tokens"] = min(bundle.get("max_tokens", 4096) * 2, 32768)
                messages.append({"role": "assistant", "content": assistant_text})
                messages.append({"role": "user",
                                 "content": "Your last tool call was cut off before the "
                                            "arguments were complete. Retry the same tool "
                                            "call with the full arguments."})
                _emit(run_id, "phase", {"phase": "retry_empty_args"})
                continue


            stripped = assistant_text.strip()
            # Empty-args fallback: structured tool_calls sometimes come back
            # with empty args when the argument is huge (long HTML, big code).
            # In that case, prefer the raw-text parse.
            if calls and isinstance(calls, list):
                if any(not c.get("args") for c in calls):
                    _raw = _parse_tool_calls(assistant_text)
                    if _raw and any(c.get("args") for c in _raw):
                        calls = _raw



            # ── Decision ────────────────────────────────────────────
            # A) calls non-empty → fall through, execute them below.
            # B) calls empty + we already ran a tool → accept text as
            #    the final answer and stop.
            # C) calls empty + no tools yet → nudge once, then accept.

            if not calls and tool_calls_made > 0:
                # Only emit if nothing was streamed. The stream loop already
                # emits each fragment, so re-emitting here duplicates the
                # entire answer.
                _was_streamed = bool("".join(assistant_text_parts).strip())
                final_text = cleaned_text or stripped or "(no text produced)"
                if "<task_complete>" in final_text:
                    k = final_text.find("<task_complete>")
                    tail = final_text[k + len("<task_complete>"):].lstrip()
                    if tail:
                        final_text = tail
                if not _was_streamed:
                    _emit(run_id, "token", {"content": final_text})
                save_message(conversation_id, "assistant", final_text,
                             "".join(reasoning_parts) or None)
                _db_update_run(run_id, status="done",
                               final_answer=final_text,
                               tool_calls_made=tool_calls_made,
                               stop_reason="final_answer")
                _emit(run_id, "done", {})
                break

            if not calls and tool_calls_made == 0:
                if getattr(_agent_worker, "_nudged_this_call", False):
                    final_text = cleaned_text or stripped or "(no text produced)"
                    _emit(run_id, "token", {"content": final_text})
                    save_message(conversation_id, "assistant", final_text, None)
                    _db_update_run(run_id, status="done",
                                   final_answer=final_text,
                                   tool_calls_made=tool_calls_made,
                                   stop_reason="accepted_without_tool")
                    _emit(run_id, "done", {})
                    break
                _agent_worker._nudged_this_call = True
                _emit(run_id, "phase", {"phase": "continuing"})
                messages.append({"role": "assistant",
                                 "content": assistant_text or "(empty)"})
                messages.append({"role": "user",
                                 "content": "If the task is done, reply "
                                            "starting with <task_complete>. "
                                            "Otherwise emit the next <tool_call>."})
                continue

            # Fall through: calls is non-empty, execute tools below.
            structured_calls = []
            for i, call in enumerate(calls):
                structured_calls.append({
                    "id": f"call_{tool_calls_made + i}",
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call["args"]),
                    },
                })
            messages.append({
                "role": "assistant",
                "content": "",
                "tool_calls": structured_calls,
            })

            turns_without_tool = 0
            for i, call in enumerate(calls):
                if tool_calls_made >= max_tool_calls:
                    _emit(run_id, "phase", {"phase": "max_tool_calls_reached"})
                    # Force a final answer with the marker protocol.
                    messages.append({"role": "assistant", "content": assistant_text})
                    messages.append({
                        "role": "user",
                        "content": (
                            "Maximum tool calls reached. Stop calling tools. "
                            "Reply with <task_complete> on its own line followed "
                            "by your best answer using what you already know."
                        )
                    })
                    break
                tool_calls_made += 1
                _emit(run_id, "tool_call",
                      {"name": call["name"], "args": call["args"]})
                sig = call["name"] + ":" + json.dumps(call.get("args", {}), sort_keys=True)[:200]
                recent_tool_signatures.append(sig)
                if len(recent_tool_signatures) > 6:
                    recent_tool_signatures.pop(0)

                # Detect stuck loop: last 3 calls identical
                if (len(recent_tool_signatures) >= 3
                    and recent_tool_signatures[-1] == recent_tool_signatures[-2] == recent_tool_signatures[-3]):
                    _emit(run_id, "token", {"content": "(stopped: same tool called 3 times in a row with identical args)"})
                    save_message(conversation_id, "assistant", "(stopped: tool loop)", None)
                    _db_update_run(run_id, status="done",
                                   final_answer="(stopped: tool loop detected)",
                                   tool_calls_made=tool_calls_made,
                                   error="identical tool call 3x in a row")
                    _emit(run_id, "done", {})
                    return

                result = _dispatch_tool(call["name"], call["args"], run_id)
                if result.get("ok"):
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= 3:
                        _emit(run_id, "token", {"content": "(stopped: 3 consecutive tool failures)"})
                        save_message(conversation_id, "assistant", "(stopped: repeated tool failures)", None)
                        _db_update_run(run_id, status="done",
                                       final_answer="(stopped: repeated tool failures)",
                                       tool_calls_made=tool_calls_made,
                                       error="3 consecutive tool failures")
                        _emit(run_id, "done", {})
                        return
                last_tool_result = result
                _db_update_run(run_id, tool_calls_made=tool_calls_made)

                log_result = dict(result)
                if "text" in log_result and len(log_result["text"]) > 2000:
                    log_result["text"] = log_result["text"][:2000] + "...[truncated]"
                if "data_url" in log_result:
                    log_result["data_url"] = "<image data omitted>"

                _emit(run_id, "tool_result", {
                    "name": call["name"],
                    "ok": result.get("ok", False),
                    "result": log_result,
                })

                if call["name"] == "fs.read_image" and result.get("ok"):
                    messages.append({
                        "role": "user",
                        "content": [
                            {"type": "text",
                             "text": f"Tool result for {call['name']}: image at {result['path']}"},
                            {"type": "image_url",
                             "image_url": {"url": result["data_url"]}},
                        ],
                    })
                else:
                    messages.append({
                        "role": "tool",
                        "tool_call_id": structured_calls[i]["id"],
                        "content": json.dumps(result)[:16000],
                    })

    except Exception as e:
        import traceback as _tb, sys as _s3
        _tb.print_exc(file=_s3.stderr)
        _db_update_run(run_id, status="failed", error=str(e))
        _emit(run_id, "error", {"message": str(e)})
                # Kick off async summarization (does not block)
        try:
            _maybe_summarize(conversation_id)
        except Exception:
            pass
        _emit(run_id, "done", {})


class AgentStartRequest(BaseModel):
    messages: list
    conversation_id: int | None = None
    effort: str = "auto"
    max_tool_calls: int = 40
    max_wall_s: int = 14400


def _sync_stream_run(run_id: str):
    """Sync generator that yields SSE frames from history + live sync queue."""
    import queue as _queue

    conn = get_db()
    hist = conn.execute(
        "SELECT seq, kind, payload_json FROM run_events WHERE run_id = ? ORDER BY seq ASC",
        (run_id,),
    ).fetchall()
    conn.close()

    for e in hist:
        yield _sse(e["kind"], json.loads(e["payload_json"]))

    # Already finished?
    conn = get_db()
    sr = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
    conn.close()
    if sr and sr["status"] != "running":
        return

    q = _queue.Queue()
    with _RUN_QUEUES_LOCK:
        _RUN_SYNC_QUEUES[run_id] = q

    try:
        while True:
            try:
                kind, payload = q.get(timeout=30)
            except _queue.Empty:
                yield ": keepalive\n\n"
                continue
            yield _sse(kind, payload)
            if kind == "done":
                return
    finally:
        with _RUN_QUEUES_LOCK:
            _RUN_SYNC_QUEUES.pop(run_id, None)
