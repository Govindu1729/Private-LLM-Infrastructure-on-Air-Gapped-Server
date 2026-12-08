# History

How this project evolved from a simple local chat interface to a full event-sourced agent platform.

---

## Phase 0: Bare Chat (Before ~2026-09-15)

The project started as a straightforward local chat interface — nothing fancy, just a way to talk to a locally-served LLM.

**What it looked like:**
- Single `main.py` file with a FastAPI app on port 8003
- One endpoint: `POST /chat` that forwarded requests to vLLM on port 8002
- SSE streaming for real-time token output
- SQLite database with `conversations` and `messages` tables
- React/Vite frontend on port 5173 with a single `App.jsx` component
- vLLM serving Qwen3.8-27B-FP8 across both L40S GPUs with `--tensor-parallel-size 2`

**The problem:**
The model was just a chat model. No tools. No persistence beyond message history. No way to execute code, browse the web, or delegate work. It was a fancy autocomplete.

---

## Phase 1: Agent Runtime (Around 2026-09-15)

This was the big shift: **chat became a job runner**.

**What changed:**
- Added `runs` table — every agent invocation is now a row in the database
- Added `run_events` table — every tool call, tool result, and status change is an event with a `seq` number
- Added `jobs` table — for long-running notebook executions
- `agent.py` grew the actual worker loop: `_agent_worker(run_id, ...)`
- Backend became **event-sourced**: the frontend can reconnect to a run and replay from `run_events`

**Why this matters:**
This was the key architectural decision. Once runs are durable, "what did the agent do" becomes queryable, replayable, and debuggable. Instead of asking "Did it work?", you can ask "What exact sequence of events happened during this run?"

For agent systems, this kind of observability is essential.

---

## Phase 2: Tool Layer (Mid-September 2026)

`lib.py` grew from a utility module into the real brain of the system.

**Tools added (roughly in order):**

**Filesystem:**
- `fs.tree` — Directory tree browsing
- `fs.list` — List files in a directory
- `fs.read_text` — Read text files
- `fs.search` — Search for files by pattern
- `fs.count` — Count files
- `fs.stat` — File statistics
- `fs.read_image` — Read images (for vision)
- `fs.read_notebook` — Read Jupyter notebooks

**Python execution:**
- `py.run` — Run Python scripts
- `py.run_code` — Run Python code snippets
- `py.run_and_capture` — Run and capture output

**Notebooks:**
- `nb.exec` — Execute Jupyter notebooks
- `nb.run_papermill` — Run with papermill-style execution
- Cell-level editing and job control

**Web access:**
- `web.search` — Web search
- `web.fetch` — Fetch URLs
- `web.browse` — Playwright browser automation
- `web.read_pdf` — Read PDFs
- `web.fetch_json` — Fetch JSON APIs

**Resources:**
- ArXiv paper fetching
- PDF add and chunked search/read
- Resource search and read

**Memory:**
- `memory.remember` — Store information
- `memory.recall` — Retrieve relevant memory
- Automatic conversation summarization (`conversation_summaries` table)

**Jail design:**
Reads are allowed under configured `READ_JAILS`, but writes go to `runs/<run_id>/` only. Every tool goes through `_resolve_within()` to validate path access. This prevents the agent from accidentally (or intentionally) touching protected research directories.

---

## Phase 3: Effort Router (Mid-September 2026)

Model cost per turn needed to be manageable. Not every prompt needs the same amount of reasoning or output length.

**What was added:**
- `classify_effort(messages)` → `low|medium|high|ultra|auto`
- `_score_intents(text)` — Keyword and intent scoring
- `_next_effort(effort)` — Escalation ladder
- Token budgets:
  - Low: 1,024 tokens
  - Medium: 3,072 tokens
  - High: 8,192 tokens
  - Ultra: 16,384 tokens
- "auto" runs `classify_effort` at request time

**Current state:**
It's a heuristic, not adaptive. The system classifies prompts based on keywords and intent, then allocates a token budget. Escalation on budget exhaustion was planned but not yet implemented.

**Why it matters:**
This keeps the system simple. The same pipeline handles different effort levels — the main difference is the token budget. There's no separate "simple mode" vs "complex mode" codepath.

---

## Phase 4: Frontend Rebuild (Mid-September 2026)

`App.jsx` grew to ~1100 lines. It was time to split it into components.

**Components created:**
- `MarkdownRenderer` — Render markdown with proper styling
- `CodeBlock` — Syntax-highlighted code blocks
- `ReasoningBlock` — Display model reasoning/thinking
- `ToolTrace` — Show tool calls in the message stream
- `StreamingProgress` — Phase + elapsed time + token count
- `PromptMinimap` — Navigation for long prompts
- `PreviewPane` — Preview HTML and notebook output
- `Settings` — User preferences
- `Clock` — Display current time
- `MessageActions` — Copy, retry, etc.
- `InlineAttachments` — Attach files to messages
- `ComposerAttachments` — Show attached files
- `AttachButton` — File attachment button

**Styling:**
`index.css` grew to 3300+ lines through iterative styling. The frontend evolved from a simple chat page into a custom agent debugging and interaction interface.

---

## Phase 5: Sub-Agents (2026-09-17)

Added `agent.spawn` — a tool that lets the parent agent delegate a narrow goal to a fresh, focused sub-agent. Depth-limited to 2 to avoid unbounded recursion.

**The bug (found same day):**
Sub-agents were sending `tools` to vLLM only on step 0. After the first tool call, no tools were available, so the model couldn't chain operations (e.g., `web.search` → `web.fetch`). It would emit a plan ("Let me fetch ...") or `(no answer)` and stop.

**The fix (2026-09-17):**
- `tools` now sent on every step, not just step 0
- Replies matching a plan-shaped regex (`let me`, `i'll`, ...) are rejected as final answers and re-nudged
- Nudge text tightened: explicitly forbids "describing what you plan to do"
- Failure returns changed from `ok: True` to `ok: False` so the parent knows a sub-agent gave up

**Verified:**
- BTC price chain (`web.search` → `web.fetch`) — 3 steps with real answer
- GLiRA summary chain (`resource.search` → `resource.read`) — 3 steps with real answer

**Why this matters:**
Sub-agent delegation is powerful, but it exposed a real tool-calling reliability issue. The fix made multi-step sub-agent workflows much more reliable.

---

## Phase 6: Proxy Plumbing (2026-09-17)

The server is air-gapped. Outbound web access goes through a SOCKS proxy on `localhost:1080` (SSH `-D 1080` tunnel).

**The problem:**
`SOCKS_PROXY` alone wasn't enough. Different libraries read different environment variables:
- `requests` reads `HTTPS_PROXY`
- `urllib` reads `https_proxy`
- Some libraries read `ALL_PROXY`
- Playwright doesn't read env vars at all (needs explicit `proxy` config)

**The solution:**
Export all seven proxy variables at backend startup:
```bash
export SOCKS_PROXY=socks5h://localhost:1080
export ALL_PROXY=socks5h://localhost:1080
export HTTPS_PROXY=socks5h://localhost:1080
export HTTP_PROXY=socks5h://localhost:1080
export https_proxy=socks5h://localhost:1080
export http_proxy=socks5h://localhost:1080
```

**Critical detail:**
`NO_PROXY=localhost,127.0.0.1,10.0.0.0/8` is essential. Without it, the backend's own calls to vLLM on `localhost:8002` try to route through the SOCKS proxy and fail.

**Why this matters:**
Air-gapped networking is hard. This proxy plumbing makes web access work while preventing local service calls from being routed through the proxy.

---

## Phase 7: Documentation (2026-09-17, In Progress)

This `docs/` folder. The goal: a portable snapshot any LLM can ingest to continue work without re-deriving context.

**What's documented:**
- System architecture and design principles
- Chronological history of development
- Open questions and roadmap
- Engineering challenges and solutions
- Tool categories and capabilities
- Deployment and runtime configuration

**Why this matters:**
Agent systems are complex. Documentation makes the system understandable without needing to reverse-engineer every implementation detail. It's also a showcase for recruiters and hiring managers.

---

## What's Next

The project is still evolving. See [ROADMAP.md](./ROADMAP.md) for open questions and next steps.

**High-priority items:**
- Adaptive effort controller (escalate on token exhaustion)
- Parallel sub-agents (currently synchronous)
- Web browse proxy propagation (Playwright needs explicit proxy config)
- Vision path verification (test image input end-to-end)

**Medium-priority items:**
- Tool registry cleanup (move `.bak` files)
- Memory system review (summarization triggers and quality)
- Failure mode audit (separate errors from successes)

---

## Lessons Learned

**1. Event-sourcing is worth it.**
Once runs are durable and replayable, debugging becomes much easier. This is the single most valuable architectural decision.

**2. Tools need sandboxing.**
Without jail restrictions, the agent can accidentally touch sensitive files. Path validation is essential.

**3. Proxy plumbing is hard.**
Different libraries read different env vars. You need to export all of them and carefully exclude local networks.

**4. Sub-agents expose tool-calling bugs.**
When sub-agents chain tools, they expose reliability issues that single-step chat doesn't hit. Fixing these makes the whole system more robust.

**5. Frontend complexity grows fast.**
A simple chat page becomes 1100 lines quickly. Split into components early.

**6. Documentation is part of the system.**
Without docs, you (or an LLM) have to re-derive context every time. Invest in documentation.

---

## Timeline

| Date | Phase | Key Milestone |
|------|-------|---------------|
| Before 2026-09-15 | Phase 0 | Bare chat interface |
| ~2026-09-15 | Phase 1 | Agent runtime + event-sourcing |
| Mid-September 2026 | Phase 2 | Tool layer (filesystem, python, web, memory) |
| Mid-September 2026 | Phase 3 | Effort router + token budgets |
| Mid-September 2026 | Phase 4 | Frontend rebuild + components |
| 2026-09-17 | Phase 5 | Sub-agents + tool-calling fix |
| 2026-09-17 | Phase 6 | Proxy plumbing + NO_PROXY |
| 2026-09-17 | Phase 7 | Documentation (in progress) |
