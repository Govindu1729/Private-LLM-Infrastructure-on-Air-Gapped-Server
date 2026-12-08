# Engineering Challenges

This project involved far more than connecting a frontend to a model endpoint. Many of the hardest problems came from constraints: air-gapped networking, dependency management, tool-calling correctness, and agent reliability.

---

## 1. Air-Gapped Networking & Proxy Plumbing

**The problem:**
The server is air-gapped, but certain outbound operations still need to work through a controlled SOCKS proxy. The challenge was that different libraries respect different proxy environment variables.

- `requests` reads `HTTPS_PROXY`
- `urllib` reads `https_proxy`
- Some libraries read `ALL_PROXY`
- Playwright doesn't read env vars at all (needs explicit `proxy` config)

**The solution:**
Export a full set of proxy variables at backend startup:

```bash
export SOCKS_PROXY=socks5h://localhost:1080
export ALL_PROXY=socks5h://localhost:1080
export HTTPS_PROXY=socks5h://localhost:1080
export HTTP_PROXY=socks5h://localhost:1080
export https_proxy=socks5h://localhost:1080
export http_proxy=socks5h://localhost:1080
```

**Critical detail:**
The `NO_PROXY` setting was especially important:

```bash
export NO_PROXY=localhost,127.0.0.1,10.0.0.0/8
```

Without it, local calls from the backend to the vLLM server on `localhost:8002` would accidentally be routed through the SOCKS proxy and fail.

**Why this matters:**
Air-gapped networking is hard. This proxy plumbing makes web access work while preventing local service calls from being routed through the proxy. It's a subtle but essential configuration.

---

## 2. Tool Calling Reliability in Sub-Agents

**The problem:**
During sub-agent testing, I found that sub-agents could make an initial tool call but then lose access to tools on later steps.

This caused behavior like:
- "Let me fetch that page."
- "I will search for the result."
- No actual continuation.
- Empty or plan-like final answers.

**Root cause:**
Sub-agents were sending `tools` to vLLM only on step 0. After the first tool call, no tools were available, so the model couldn't chain operations (e.g., `web.search` → `web.fetch`).

**The fix (2026-09-17):**
1. `tools` now sent on every step, not just step 0
2. Replies matching a plan-shaped regex (`let me`, `i'll`, ...) are rejected as final answers and re-nudged
3. Nudge text tightened: explicitly forbids "describing what you plan to do"
4. Failure returns changed from `ok: True` to `ok: False` so the parent knows a sub-agent gave up

**Verified:**
- BTC price chain (`web.search` → `web.fetch`) — 3 steps with real answer
- GLiRA summary chain (`resource.search` → `resource.read`) — 3 steps with real answer

**Why this matters:**
Sub-agent delegation is powerful, but it exposed a real tool-calling reliability issue. The fix made multi-step sub-agent workflows much more reliable. This kind of iterative debugging is essential for agent systems.

---

## 3. Dependency and Environment Constraints

**The problem:**
Because the machine is constrained, the project could not rely on normal deployment conveniences.

Challenges included:
- No Docker
- No Conda
- No Slurm
- No `sudo`
- Limited package installation paths
- Pre-staged Node dependencies
- CUDA/driver compatibility constraints

**The solution:**
The system was built using:
- Bare Python virtual environments
- Bare processes
- User-space tooling
- Careful environment configuration
- Minimal external deployment assumptions

**Specific workarounds:**

**Node dependencies:**
Since there's no `npm install` on the air-gapped server, all `node_modules` must be pre-staged on a local machine and transferred via `rsync`.

**CUDA compatibility:**
The system-wide CUDA 13.1 installation is incompatible with the active NVIDIA 570 driver (which supports CUDA 12.8). We use a user-space CUDA 12.9 toolkit with explicit `LD_LIBRARY_PATH` configuration.

**Python environment:**
Everything runs in a user-space virtual environment at `/data/govindu.srimaan/summer-project/vllm-env`. No system-wide package installation.

**Why this matters:**
This made the system harder to set up but much more portable within the constraints of the server. It demonstrates practical experience working under real infrastructure constraints.

---

## 4. Preventing Local Proxy Leakage

**The problem:**
A subtle but important issue was preventing local service calls from being routed through the external proxy.

The backend talks to vLLM locally on `localhost:8002`. If proxy variables are set too broadly, local requests can break.

**The solution:**
Explicitly exclude local networks and loopback addresses from proxying:

```bash
export NO_PROXY=localhost,127.0.0.1,10.0.0.0/8
```

**Why this matters:**
This is a common gotcha in air-gapped or proxy-constrained environments. Without `NO_PROXY`, the backend's own calls to vLLM would fail. It's a one-line fix that prevents hours of debugging.

---

## 5. Making Agent Behavior Debuggable

**The problem:**
Agent systems can fail in confusing ways. A model may call a tool incorrectly, misinterpret a result, stop too early, or produce a plan instead of an action.

Without observability, debugging becomes guesswork.

**The solution:**
Event-sourced design. Every meaningful step in an agent run is recorded:
- Run started
- Model requested a tool call
- Tool executed
- Tool result returned
- Model continued
- Final answer produced
- Run succeeded or failed

This allows debugging questions like:
- Which tool was called?
- What arguments were passed?
- What did the tool return?
- Did the model ignore the result?
- Did the run hit the token budget?
- Did the model stop prematurely?
- Was the failure due to tool errors or model behavior?

**Why this matters:**
For an agent system, this kind of observability is essential. Event-sourcing is the single most valuable architectural decision in this project.

---

## 6. Frontend Complexity Management

**The problem:**
The original React interface began as a single-page chat app. As features grew, the interface became too large to maintain as one monolithic component.

`App.jsx` grew to ~1100 lines. `index.css` grew to 3300+ lines.

**The solution:**
Split into dedicated components:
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

**Why this matters:**
Frontend complexity grows fast. A simple chat page becomes 1100 lines quickly. Splitting into components early improves maintainability and makes the frontend easier to extend.

---

## 7. Air-Gapped Qwen4 Single-GPU Migration

**The problem:**
Deploying the newly released Qwen4-35B-A3B (MoE) model on a single L40S presented unique infrastructure challenges on the air-gapped server.

**Challenge 1: GLIBC Mismatch**
Pre-built `llama.cpp` binaries require Ubuntu 24.04 (`GLIBC_2.38`), but Flair2 runs Ubuntu 22.04 (`GLIBC 2.35`). Because `sudo` and `Docker` are forbidden, the only path was to compile `llama.cpp` entirely from source in user-space.

**Challenge 2: User-Space CUDA Unification**
The system-wide CUDA 13.1 installation is incompatible with the active NVIDIA 570 driver. To bypass this, a unified symlink tree (`cuda-12.9-unified/`) was constructed by extracting and injecting missing `libcublas` and `cuda_cccl` headers directly from NVIDIA's Ubuntu 22.04 `.deb` packages.

**Challenge 3: Air-Gapped Transfer Pipeline**
Because the server has no outbound internet, the CMake binary, source code, injected CUDA headers, and 36 GB of GGUF model weights were downloaded on a local Mac and transferred via `rsync`.

**The solution:**
1. Compile `llama.cpp` from source on Flair2, linking against native `GLIBC 2.35`
2. Create unified CUDA 12.9 toolkit with symlinks and injected headers
3. Transfer all assets via `rsync` from local Mac
4. Launch with explicit `CUDA_HOME`, `LD_LIBRARY_PATH`, and `CUDA_VISIBLE_DEVICES=0` to isolate to GPU 0

**Result:**
A secondary, isolated OpenAI-compatible endpoint on port `8012`, allowing the backend to route high-effort agentic tasks to the 35B MoE model while maintaining the 32K context window on the primary 27B model.

**Why this matters:**
This demonstrates practical experience with:
- Cross-compilation and GLIBC compatibility
- User-space CUDA toolkit construction
- Air-gapped asset transfer pipelines
- GPU isolation and resource management

See [QWEN4-MIGRATION.md](./QWEN4-MIGRATION.md) for the full technical details.

---

## 8. Effort-Based Token Budgeting

**The problem:**
Not every prompt needs the same amount of reasoning or output length. A simple "hello" doesn't need 16K tokens, but a complex research task might.

Without budgeting, the model either:
- Truncates long answers (loses the result)
- Wastes tokens on easy prompts (over-budgeted)

**The solution:**
An effort router that classifies prompts into broad effort tiers:

| Effort level | Token budget |
|---|---:|
| Low | 1,024 |
| Medium | 3,072 |
| High | 8,192 |
| Ultra | 16,384 |

The current implementation is heuristic-based, using keyword and intent scoring:
- `classify_effort(messages)` → `low|medium|high|ultra|auto`
- `_score_intents(text)` — Keyword and intent scoring
- `_next_effort(effort)` — Escalation ladder
- "auto" runs `classify_effort` at request time

**Current state:**
It's a heuristic, not adaptive. Once a budget is chosen, it doesn't change for that turn.

**Future work:**
Adaptive escalation on token exhaustion. If a run hits `max_tokens` with `finish_reason=length`, re-run with the next effort tier and merge the answers.

**Why this matters:**
This keeps the system simple. The same pipeline handles different effort levels — the main difference is the token budget. There's no separate "simple mode" vs "complex mode" codepath.

---

## 9. Sandboxed Tool Execution

**The problem:**
The agent needs to read files, run code, and browse the web. But giving it unrestricted filesystem access is dangerous. It could accidentally (or intentionally) touch protected research directories.

**The solution:**
A jail model with path validation:
- Reads are allowed only inside configured `READ_JAILS`
- Writes are restricted to the run's own sandbox directory (`runs/<run_id>/`)
- Every tool goes through `_resolve_within()` to validate path access

**Example:**
```python
# Allowed: read files in READ_JAILS
fs.read("/data/govindu.srimaan/summer-project/agent/backend/main.py")

# Blocked: write outside run sandbox
fs.write("/home/user/important_file.txt", "malicious content")

# Allowed: write inside run sandbox
fs.write("runs/abc123/output.txt", "agent output")
```

**Why this matters:**
This design allows the agent to be useful without giving it unrestricted filesystem access. It's a practical security model that balances capability and safety.

---

## 10. Reconnect and Replay for Agent Runs

**The problem:**
Agent runs can take minutes or hours. If the frontend disconnects (network issue, browser refresh), the user loses visibility into what the agent is doing.

**The solution:**
Event-sourced runs with monotonic sequence numbers. The frontend can reconnect and replay from the last event ID:

1. Frontend connects to `GET /runs/{id}/stream` (SSE)
2. Backend streams events with `seq` numbers
3. If connection drops, frontend reconnects with `Last-Event-ID`
4. Backend replays from that `seq` forward

**Why this matters:**
Runs are durable and recoverable. The user can refresh the browser and still see what the agent did. This is essential for long-running agent tasks.

---

## Lessons Learned

**1. Constraints drive creativity.**
Air-gapped networking, no Docker, no `sudo` — these constraints made the project harder but also more interesting. You learn more from working under constraints than from having everything available.

**2. Observability is essential.**
Event-sourcing makes debugging possible. Without it, you're guessing. With it, you can replay exactly what happened.

**3. Proxy plumbing is subtle.**
Different libraries read different env vars. You need to export all of them and carefully exclude local networks. One missing `NO_PROXY` can break everything.

**4. Tool-calling bugs are real.**
Sub-agents expose reliability issues that single-step chat doesn't hit. Iterative debugging is essential.

**5. Frontend complexity grows fast.**
A simple chat page becomes 1100 lines quickly. Split into components early.

**6. Security models matter.**
Sandboxed tool execution prevents the agent from accidentally touching sensitive files. Path validation is essential.

**7. Documentation is part of the system.**
Without docs, you (or an LLM) have to re-derive context every time. Invest in documentation.
