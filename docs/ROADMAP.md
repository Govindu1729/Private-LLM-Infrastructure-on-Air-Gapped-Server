# Roadmap

Open questions, limitations, and next steps. Ordered roughly by leverage, not by ease.

---

## High Priority

These items have the highest impact on system capability and reliability.

---

### 1. Adaptive Effort Controller

**Current state:**
`classify_effort` is a keyword/intent heuristic. Once a budget is set, it never changes for that turn.

**Target:**
Escalate on exhaustion. If a run hits `max_tokens` with `finish_reason=length`, re-run with the next effort tier and merge the answers. Or continue from where it stopped.

**Why it's high-leverage:**
Every long reasoning task is currently either truncated (loses the answer) or wastes tokens (over-budgeted on easy prompts). Fixing this is worth real time savings.

**Dataset available:**
96 runs, 26,633 run events. Can measure `finish_reason=length` rate by effort level today.

**Implementation approach:**
1. Monitor `finish_reason` in model responses
2. If `finish_reason=length`, check current effort tier
3. Escalate to next tier (low → medium → high → ultra)
4. Either:
   - Re-run from scratch with higher budget and merge answers
   - Continue from where it stopped with remaining budget
5. Log escalation events for analysis

**Success metrics:**
- Reduction in truncated answers
- Reduction in wasted tokens on easy prompts
- User satisfaction with response completeness

---

### 2. Parallel Sub-Agents

**Current state:**
`tool_agent_spawn` is synchronous. Three "parallel" sub-agents in the prompt actually run back-to-back.

**The ask:**
Add `agent.spawn_many(goals)` that runs each goal in a thread.

**Blocker:**
Shared mutable state — `_spawn_state.depth`, `_spawn_state.parent_run_id`, and reads of `TOOLS`/`TOOL_SCHEMAS`. Not thread-safe as-is.

**Options:**
1. Fix it properly:
   - Use `threading.local()` for depth and parent run ID
   - Add a lock around the tool registry
   - Ensure database writes are thread-safe
2. Relabel the prompt:
   - Stop claiming "parallel" in the system prompt
   - Document that sub-agents run sequentially
   - Accept the limitation for now

**Decision pending:**
Fix it properly, or relabel the prompt to stop claiming "parallel".

**Implementation approach (if fixing):**
1. Convert `_spawn_state` to use `threading.local()`
2. Add `threading.Lock()` around tool registry reads
3. Ensure `RunEventStore.append()` is thread-safe (SQLite WAL mode helps)
4. Implement `agent.spawn_many(goals)` using `concurrent.futures.ThreadPoolExecutor`
5. Test with multiple sub-agents running in parallel

**Success metrics:**
- Sub-agents actually run in parallel
- No race conditions or data corruption
- Measurable speedup on multi-goal tasks

---

### 3. Web Browse Proxy Propagation

**Current state:**
`web.browse` (Playwright) fails with `net::ERR_NO_SUPPORTED_PROXIES` when called from inside the running backend, but works when run manually from a shell with `SOCKS_PROXY=socks5h://localhost:1080`.

**Hypothesis:**
Playwright does not read `SOCKS_PROXY` or any env var — it needs `proxy={"server": "..."}` at `chromium.launch()`. The env-var-only approach works for `requests` but not for the browser.

**Next:**
Check `tool_web_browse` in `lib.py` and add explicit proxy launch args.

**Implementation approach:**
1. Read proxy configuration from environment variables
2. Parse into Playwright-compatible format
3. Pass `proxy={"server": "socks5://localhost:1080"}` to `chromium.launch()`
4. Test with a simple web browse task
5. Ensure proxy is only used for external URLs, not local calls

**Success metrics:**
- `web.browse` works from inside the backend
- No proxy leakage to local calls
- Successful web browsing in agent runs

---

### 4. Vision Path Verification

**Current state:**
`fs.read_image` exists. The model card says vision-language. But whether vLLM was started with the vision tower enabled is unverified.

**Next:**
1. `curl localhost:8002/v1/models | python -m json.tool` and look for `vision` in the model config
2. Test an actual image input through `/chat`
3. Verify the model can describe the image content
4. Test with different image formats (JPEG, PNG, GIF)

**Implementation approach:**
1. Check vLLM model configuration for vision support
2. If vision is not enabled, restart vLLM with `--vision` flag
3. Create a test endpoint that accepts image uploads
4. Test with sample images and verify model responses
5. Document the vision workflow

**Success metrics:**
- Vision tower is enabled in vLLM
- Model can describe image content
- `fs.read_image` works end-to-end

---

## Medium Priority

These items improve system quality and maintainability.

---

### 5. Tool Registry Cleanup

**Current state:**
`backend/` has ~120 `.bak` files. `frontend/src/` has ~25. If any tool globs `*.py` in `backend/`, it will pick up stale copies.

**Fix:**
Move all `.bak` into `backend/_bak/` and `frontend/src/_bak/`. One command, no data loss.

**Implementation:**
```bash
# Create backup directories
mkdir -p backend/_bak frontend/src/_bak

# Move .bak files
find backend -name "*.bak" -exec mv {} backend/_bak/ \;
find frontend/src -name "*.bak" -exec mv {} frontend/src/_bak/ \;

# Verify
ls backend/_bak/ | wc -l
ls frontend/src/_bak/ | wc -l
```

**Success metrics:**
- No `.bak` files in main directories
- Tools don't pick up stale copies
- Backup files are preserved

---

### 6. Memory System Review

**Current state:**
`conversation_summaries` has 20 rows from 495 messages. That means ~4% of the conversation history is summarized. The rest is either recent or discarded.

**Questions:**
- What's the summarization trigger? Turn count? Token count?
- Is `_retrieve_relevant_summaries` returning useful hits?
- Are `memories` (12 rows) being written automatically, or only via explicit `memory.remember` calls?

**Next:**
1. Run a manual query against `conversation_summaries` for a recent conversation
2. Eyeball the summary quality
3. Check summarization triggers in the code
4. Test `memory.recall` with relevant queries
5. Tune summarization frequency and retrieval relevance

**Implementation approach:**
1. Query the database to analyze summarization patterns
2. Review the summarization trigger logic in `lib.py`
3. Test retrieval with known-relevant queries
4. Adjust summarization frequency if needed
5. Document the memory system workflow

**Success metrics:**
- Summaries are generated at appropriate intervals
- Retrieval returns relevant summaries
- Memory system is well-documented

---

### 7. Failure Mode Audit

**From the DB (2026-09-17):**
Several runs failed with:
- `error: 3 consecutive tool failures` — killed at a threshold
- `error: final answer after tool` — that's a success, but the `error` field is populated anyway

**Fix:**
Audit `_db_update_run` and the worker to ensure the `error` column only contains actual errors. The current data is misleading.

**Implementation approach:**
1. Review `_db_update_run` in `lib.py`
2. Separate true errors from success states
3. Add a `status` column with values like `success`, `failed`, `cancelled`
4. Only populate `error` when `status=failed`
5. Update existing data to correct misleading error fields

**Success metrics:**
- `error` column only contains actual errors
- Run status is unambiguous
- Analytics over runs are trustworthy

---

### 8. Frontend `BACKEND_URL = ''`

**Current state:**
`App.jsx` line 12 has `const BACKEND_URL = ''`. All requests are relative, proxied by Vite.

**Risk:**
If the frontend is ever built for production and served from a different origin, this silently breaks.

**Next:**
Decide whether to keep proxy-only (dev) or move to a config-driven base URL.

**Options:**
1. Keep proxy-only:
   - Simpler for development
   - Requires Vite proxy in production
   - No configuration needed
2. Config-driven:
   - `const BACKEND_URL = import.meta.env.VITE_BACKEND_URL || ''`
   - Works in any deployment
   - Requires environment configuration

**Decision pending:**
Keep proxy-only, or move to config-driven.

**Implementation approach (if config-driven):**
1. Add `VITE_BACKEND_URL` to `.env` files
2. Update `App.jsx` to read from `import.meta.env`
3. Document the configuration in deployment docs
4. Test with both dev and production builds

**Success metrics:**
- Frontend works in any deployment
- Configuration is documented
- No silent failures

---

## Low Priority

These items are nice-to-have but not blocking.

---

### 9. Documentation Loop

**Current state:**
`docs/` exists but is not yet wired into a routine.

**Next:**
1. Decide cadence (weekly? after each major change?)
2. Automate `99-CONTEXT-FOR-LLM.md` regeneration
3. Test that a fresh LLM can answer basic questions from that file

**Implementation approach:**
1. Set a documentation update schedule
2. Create a script to regenerate `99-CONTEXT-FOR-LLM.md`
3. Test with a fresh LLM session to verify completeness
4. Document the update process

**Success metrics:**
- Documentation is up-to-date
- `99-CONTEXT-FOR-LLM.md` can be regenerated automatically
- Fresh LLM sessions can answer questions from the context file

---

### 10. The 34 .ipynb Files Under ~/project

**Not part of the agent project.** Read-only reference. But: the agent can read them, and the user's real research depends on them.

**Worth a pass to make sure:**
- Nothing the agent does can corrupt them
- Write jails don't overlap with `~/project`
- Read access is appropriate

**Implementation approach:**
1. Review `READ_JAILS` configuration
2. Ensure `~/project` is in read jails but not write jails
3. Test that the agent can read notebooks but not write to `~/project`
4. Document the protection strategy

**Success metrics:**
- `~/project` is read-only for the agent
- Write jails don't overlap
- Research notebooks are protected

---

## Known Limitations

These are documented limitations that may or may not be addressed.

---

### Air-Gapped Constraints

The server is air-gapped with no Docker, Conda, Slurm, or `sudo`. This makes deployment harder but also more interesting.

**Impact:**
- No easy dependency management
- Pre-staged Node dependencies
- User-space CUDA toolkit
- Careful environment configuration

**Mitigation:**
- Document all workarounds
- Create deployment scripts
- Maintain a knowledge base

---

### No Full RAG

Resources exist (arxiv, PDFs) with chunked search, but there's no embedding index. Search is lexical over chunks.

**Impact:**
- Less accurate resource search
- No semantic similarity
- Manual chunking required

**Future work:**
- Add embedding model
- Create vector index
- Implement semantic search

---

### No Authentication

The system is single-user with no authentication. Anyone with network access can use it.

**Impact:**
- Security risk if exposed
- No user tracking
- No access control

**Mitigation:**
- Keep on private network
- Use firewall rules
- Document the limitation

---

## What's Not Planned

These items are explicitly not planned:

- **Cloud deployment:** The project is designed for local, air-gapped deployment
- **Multi-user support:** Single-user system by design
- **Mobile app:** Web frontend is sufficient
- **Real-time collaboration:** Not a use case
- **Plugin system:** Tools are built-in, not pluggable

---

## How to Contribute

If you want to work on any of these items:

1. Read the relevant documentation in `docs/`
2. Check the current implementation in the codebase
3. Propose a solution
4. Implement and test
5. Update documentation

---

## Success Criteria

The project is successful if:

1. **Agent runs are reliable:** Multi-step tool workflows work consistently
2. **Observability is strong:** Every agent step is recorded and replayable
3. **Constraints are respected:** Air-gapped, no Docker, user-space only
4. **Documentation is complete:** A fresh LLM can understand the system
5. **Engineering challenges are solved:** Proxy plumbing, tool-calling, sandboxing

---

## Closing Note

This roadmap is a living document. As the project evolves, items will be added, removed, or reprioritized.

The goal is not to build everything, but to build the right things well. Constraint-driven design is what makes this project interesting. It's not about using the latest framework — it's about building a practical, observable, local agent system from first principles.
