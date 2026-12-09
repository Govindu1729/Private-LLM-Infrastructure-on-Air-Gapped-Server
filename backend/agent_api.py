import asyncio, json, os, uuid

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from files_api import TOKEN_FILE, authed

router = APIRouter()
LLAMA = os.environ.get("LLAMA_URL", "http://127.0.0.1:8012").rstrip("/")
SELF = os.environ.get("SELF_URL", "http://127.0.0.1:8003").rstrip("/")
EXEC_TIMEOUT = int(os.environ.get("AGENT_EXEC_TIMEOUT", "30"))

TOOLS = [{
    "type": "function",
    "function": {
        "name": "run_python",
        "description": ("Run a complete, self-contained Python 3 script in a sandbox (numpy, scipy, matplotlib, sympy, "
                        "pandas, PIL; no network; 30 s limit). print() results. Save figures with "
                        "fig.savefig('name.png', dpi=120, bbox_inches='tight'); never plt.show()."),
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "The full Python source to execute."}},
            "required": ["code"],
        },
    },
}]


def sse(obj) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def clip(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + "\n...[truncated]"


async def run_python(client: httpx.AsyncClient, code: str) -> dict:
    try:
        tok = TOKEN_FILE.read_text().strip()
        r = await client.post(SELF + "/api/exec", json={"code": code, "timeout": EXEC_TIMEOUT},
                              headers={"X-Flair-Token": tok}, timeout=EXEC_TIMEOUT + 20)
        if r.status_code != 200:
            return {"ok": False, "error": f"exec HTTP {r.status_code}: {r.text[:200]}"}
        return r.json()
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def result_text(res: dict) -> str:
    out = []
    if res.get("timed_out"):
        out.append("TIMED OUT")
    out.append("status: " + ("ok" if res.get("ok") else f"failed (exit {res.get('exit_code')})"))
    if res.get("error"):
        out.append("error: " + clip(str(res["error"]), 1000))
    if res.get("stdout"):
        out.append("stdout:\n" + clip(res["stdout"], 4000))
    if res.get("stderr"):
        out.append("stderr:\n" + clip(res["stderr"], 3000))
    names = [f.get("name") for f in (res.get("files") or [])]
    if names:
        out.append("files saved: " + ", ".join(str(n) for n in names))
    return "\n\n".join(out)


def figure_message(files):
    parts = []
    for f in files:
        mime, b64 = f.get("mime", ""), f.get("b64") or ""
        if mime in ("image/png", "image/jpeg") and 0 < len(b64) < 3_000_000:
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        if len(parts) >= 2:
            break
    if not parts:
        return None
    parts.append({"type": "text", "text": "These are the figures your code just produced. Use them only to check the "
                                          "result. Do not run more code unless a figure is clearly broken."})
    return {"role": "user", "content": parts}


async def one_round(client: httpx.AsyncClient, payload: dict):
    content, reasoning, calls = [], [], {}
    async with client.stream("POST", LLAMA + "/v1/chat/completions", json=payload) as r:
        if r.status_code != 200:
            txt = (await r.aread()).decode("utf-8", "replace")[:400]
            raise RuntimeError(f"llama.cpp HTTP {r.status_code}: {txt}")
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            d = line[5:].strip()
            if not d or d == "[DONE]":
                continue
            try:
                j = json.loads(d)
            except ValueError:
                continue
            if j.get("error"):
                raise RuntimeError(json.dumps(j["error"])[:400])
            dl = ((j.get("choices") or [{}])[0].get("delta")) or {}
            rc = dl.get("reasoning_content")
            if rc:
                reasoning.append(rc)
                yield ("reasoning", rc)
            ct = dl.get("content")
            if ct:
                content.append(ct)
                yield ("content", ct)
            for tc in dl.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name") and not slot["name"]:
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["args"] += fn["arguments"]
    yield ("done", "".join(content), "".join(reasoning), [calls[k] for k in sorted(calls)])


@router.post("/api/agent/stream")
async def agent_stream(request: Request):
    if not authed(request):
        return JSONResponse({"detail": "bad or missing exec token"}, status_code=401)
    body = await request.json()
    max_rounds = max(1, min(int(body.get("max_tool_rounds") or 3), 6))
    vision = body.get("vision", True) is not False

    def payload_for(messages, use_tools):
        p = {"model": body.get("model_id") or "qwen4", "messages": messages, "stream": True,
             "temperature": body.get("temperature", 0.7), "max_tokens": body.get("max_tokens", 4096)}
        if body.get("chat_template_kwargs"):
            p["chat_template_kwargs"] = body["chat_template_kwargs"]
        if use_tools:
            p["tools"] = TOOLS
            p["parallel_tool_calls"] = False
        return p

    async def gen():
        messages = list(body.get("messages") or [])
        emitted = False
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(900.0, connect=10.0)) as client:
                for rnd in range(max_rounds + 1):
                    use_tools = rnd < max_rounds          # last pass offers no tools: forces a final answer
                    sep_pending = rnd > 0 and emitted
                    text, calls = "", []
                    async for ev in one_round(client, payload_for(messages, use_tools)):
                        if ev[0] == "reasoning":
                            yield sse({"choices": [{"delta": {"reasoning_content": ev[1]}}]})
                        elif ev[0] == "content":
                            if sep_pending:
                                yield sse({"choices": [{"delta": {"content": "\n\n"}}]})
                                sep_pending = False
                            emitted = True
                            yield sse({"choices": [{"delta": {"content": ev[1]}}]})
                        else:
                            text, calls = ev[1], ev[3]
                    if not calls or not use_tools:
                        break
                    prepared = []
                    for c in calls[:2]:
                        try:
                            args = json.loads(c["args"] or "{}")
                        except ValueError:
                            args = None
                        prepared.append((c["id"] or "call_" + uuid.uuid4().hex[:8], c["name"] or "run_python", args))
                    messages.append({"role": "assistant", "content": text, "tool_calls": [
                        {"id": cid, "type": "function",
                         "function": {"name": name, "arguments": json.dumps(args) if isinstance(args, dict) else "{}"}}
                        for cid, name, args in prepared]})
                    figs = []
                    for cid, name, args in prepared:
                        code = args.get("code") if isinstance(args, dict) else None
                        yield sse({"flair": {"type": "tool_start", "id": cid, "name": name,
                                             "code": code if isinstance(code, str) else ""}})
                        if name != "run_python":
                            res = {"ok": False, "error": f"unknown tool {name!r}; only run_python exists"}
                        elif not isinstance(code, str) or not code.strip():
                            res = {"ok": False, "error": "missing 'code' argument (a non-empty string of Python source)"}
                        else:
                            res = await run_python(client, code)
                        files = res.get("files") or []
                        yield sse({"flair": {
                            "type": "tool_result", "id": cid, "ok": bool(res.get("ok")),
                            "exit_code": res.get("exit_code"), "timed_out": bool(res.get("timed_out")),
                            "stdout": clip(res.get("stdout", ""), 20000),
                            "stderr": clip(res.get("stderr") or res.get("error") or "", 8000),
                            "ms": res.get("ms"),
                            "files": [{"name": f.get("name"), "mime": f.get("mime"), "b64": f.get("b64")} for f in files]}})
                        messages.append({"role": "tool", "tool_call_id": cid, "content": result_text(res)})
                        figs.extend(files)
                    if vision:
                        fm = figure_message(figs)
                        if fm:
                            messages.append(fm)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            yield sse({"error": f"agent: {type(e).__name__}: {e}"})
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
