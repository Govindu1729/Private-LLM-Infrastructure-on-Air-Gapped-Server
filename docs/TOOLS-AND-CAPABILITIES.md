# Tools & Capabilities

What the agent can do, how tools are sandboxed, and current system capabilities.

---

## Tool Categories

The agent has access to a controlled tool layer. Tools are not arbitrary shell access — they are mediated through a security model with path validation and sandboxing.

---

### Filesystem Tools

**Purpose:** Explore and read permitted files.

**Tools:**
- `fs.tree` — Directory tree browsing
- `fs.list` — List files in a directory
- `fs.read_text` — Read text files
- `fs.search` — Search for files by pattern
- `fs.count` — Count files
- `fs.stat` — File statistics
- `fs.read_image` — Read images (for vision)
- `fs.read_notebook` — Read Jupyter notebooks

**Sandboxing:**
Reads are allowed only inside configured `READ_JAILS`. Path access is validated via `_resolve_within()` before execution.

**Example:**
```python
# Allowed: read files in READ_JAILS
fs.read("/data/govindu.srimaan/summer-project/agent/backend/main.py")

# Blocked: read outside jails
fs.read("/home/user/sensitive_file.txt")
```

---

### Python Execution Tools

**Purpose:** Run controlled Python snippets and capture output.

**Tools:**
- `py.run` — Run Python scripts
- `py.run_code` — Run Python code snippets
- `py.run_and_capture` — Run and capture output

**Sandboxing:**
Python execution runs inside a controlled run directory. The initial execution mode is CPU-only so it does not compete with vLLM for GPU resources.

**Example:**
```python
# Run code and capture output
py.run_code("print('Hello, world!')")
# Returns: {"output": "Hello, world!\n", "error": None}
```

---

### Notebook Tools

**Purpose:** Execute and inspect Jupyter notebooks.

**Tools:**
- `nb.exec` — Execute Jupyter notebooks
- `nb.run_papermill` — Run with papermill-style execution
- Cell-level editing and job control

**Sandboxing:**
Notebooks are executed as background jobs. Output is stored in the run's sandbox directory.

**Example:**
```python
# Execute a notebook
nb.exec("/data/govindu.srimaan/summer-project/notebooks/analysis.ipynb")
# Returns: {"job_id": "abc123", "status": "running"}
```

---

### Web Tools

**Purpose:** Controlled external access through the SOCKS proxy.

**Tools:**
- `web.search` — Web search
- `web.fetch` — Fetch URLs
- `web.browse` — Playwright browser automation
- `web.read_pdf` — Read PDFs
- `web.fetch_json` — Fetch JSON APIs

**Sandboxing:**
All web access goes through the SOCKS proxy on `localhost:1080`. The backend exports all seven proxy environment variables to ensure compatibility across different libraries.

**Example:**
```python
# Search the web
web.search("latest AI research 2026")
# Returns: [{"title": "...", "url": "...", "snippet": "..."}, ...]

# Fetch a URL
web.fetch("https://arxiv.org/abs/2601.12345")
# Returns: {"status": 200, "content": "..."}
```

**Known issue:**
Playwright browser automation currently has proxy propagation issues when invoked from inside the backend. The likely fix is to pass explicit proxy arguments to the browser launcher instead of relying only on environment variables.

---

### Resource Tools

**Purpose:** Work with documents and research resources.

**Tools:**
- `resource.search` — Search resources
- `resource.read` — Read resource documents
- `resource.add_arxiv` — Add ArXiv papers
- `resource.chunk_pdf` — Chunk PDFs for search
- `resource.search_pdf` — Search within PDFs

**Sandboxing:**
Resources are stored in a dedicated resource directory. The agent can search and read but not modify the resource library.

**Example:**
```python
# Search resources
resource.search("GLiRA graph neural networks")
# Returns: [{"doc_id": "...", "title": "...", "relevance": 0.85}, ...]

# Read a resource
resource.read("doc_abc123", page=0)
# Returns: {"content": "...", "page": 0, "total_pages": 15}
```

---

### Memory Tools

**Purpose:** Store and recall information across conversations.

**Tools:**
- `memory.remember` — Store information
- `memory.recall` — Retrieve relevant memory
- Automatic conversation summarization

**Storage:**
Memories are stored in the `memories` table in SQLite. Conversation summaries are stored in `conversation_summaries`.

**Example:**
```python
# Remember something
memory.remember("User prefers concise answers", importance=0.8)

# Recall relevant memories
memory.recall("user preferences")
# Returns: [{"content": "User prefers concise answers", "importance": 0.8}, ...]
```

**Current state:**
The memory system exists but needs review:
- When should summaries be generated?
- Are summaries being retrieved effectively?
- Are memories written automatically or only explicitly?
- How can summary quality be evaluated?

---

### Agent Tools

**Purpose:** Delegate work to focused sub-agents.

**Tools:**
- `agent.spawn` — Spawn a sub-agent for a narrow goal

**Constraints:**
- Depth-limited to 2 to avoid unbounded recursion
- Sub-agents receive tools on every step (not just step 0)
- Plan-shaped final answers are rejected and re-nudged
- Failure returns are propagated to the parent agent

**Example:**
```python
# Spawn a sub-agent
agent.spawn("Find the current price of Bitcoin and summarize recent news")
# Returns: {"status": "completed", "result": "Bitcoin is currently..."}
```

**Bug fixed (2026-09-17):**
Sub-agents initially received tools only on their first step. After the first tool call, tools disappeared, causing the model to stop or describe what it planned to do instead of continuing. This was fixed by ensuring tools are provided on every step.

---

## Excluded Interfaces

The following are explicitly **not** available to the agent:

- `bash` — No arbitrary shell access
- `pip install` — No package installation
- `git` — No version control operations
- Network access — Only through controlled web tools
- `vllm-env` modification — No environment changes
- Served-model modification — No model configuration changes

**Why?**
The agent is designed around least privilege. It can read files, run code, and browse the web, but within strict boundaries. This prevents the agent from accidentally (or intentionally) breaking the system.

---

## Effort-Based Token Budgeting

Not every prompt needs the same amount of reasoning or output length. The system includes an effort router that classifies prompts into broad effort tiers:

| Effort level | Token budget |
|---|---:|
| Low | 1,024 |
| Medium | 3,072 |
| High | 8,192 |
| Ultra | 16,384 |

**How it works:**
1. User sends a message with `effort: "auto"` (or explicit tier)
2. `classify_effort(messages)` runs keyword and intent scoring
3. Token budget is selected based on the score
4. Model is called with `max_tokens` set to the budget

**Current state:**
It's a heuristic, not adaptive. Once a budget is chosen, it doesn't change for that turn.

**Future work:**
Adaptive escalation on token exhaustion. If a run hits `max_tokens` with `finish_reason=length`, re-run with the next effort tier and merge the answers.

---

## Current Capabilities

The system can currently:

**Chat:**
- Chat with a locally hosted large language model
- Stream responses through a custom UI
- Maintain conversation history

**Agent runs:**
- Execute multi-step tool workflows
- Record every step as an event
- Replay run events for debugging
- Reconnect and resume on disconnect

**Tools:**
- Run Python code
- Read and search permitted files
- Access web resources through a proxy
- Execute Jupyter notebooks
- Spawn sub-agents for focused tasks

**Persistence:**
- Store conversation history
- Store agent run history
- Save memory entries
- Generate conversation summaries

**Observability:**
- Replay run events
- Inspect tool calls and results
- Debug agent behavior
- Query run history

**Recovery:**
- Manage long-running jobs
- Recover from orphaned runs
- Clean up on backend restart

---

## Known Limitations

**1. Adaptive effort controller**
The current effort router is heuristic. Once a token budget is chosen, it does not adapt during the turn. If a run hits `max_tokens`, it doesn't escalate.

**2. Parallel sub-agents**
Sub-agent spawning is currently synchronous. If the prompt asks for multiple sub-agents, they run one after another.

**3. Web browse proxy**
Playwright browser automation has proxy propagation issues when invoked from inside the backend. It needs explicit proxy configuration.

**4. Vision path**
The model and tooling include image-related capabilities, but the vision path needs end-to-end verification.

**5. Memory system**
The memory and summarization system exists but needs review. Summarization triggers, retrieval effectiveness, and quality evaluation are open questions.

**6. Failure mode auditing**
Some run records currently mark successful completions with misleading error fields. Run status semantics need improvement.

---

## Security Model

The agent is designed around **least privilege**:

**Allowed:**
- Read files inside `READ_JAILS`
- Write files inside `runs/<run_id>/` sandbox
- Run Python code (CPU-only)
- Execute notebooks
- Search and read resources
- Browse the web through proxy
- Store and recall memories
- Spawn sub-agents (depth-limited)

**Excluded:**
- Arbitrary shell access
- Package installation
- Version control operations
- Unrestricted network access
- Environment modification
- Model configuration changes

**Path validation:**
Every tool goes through `_resolve_within()` to validate path access. This prevents the agent from accidentally touching protected research directories.

**Example:**
```python
# Allowed: write inside run sandbox
fs.write("runs/abc123/output.txt", "agent output")

# Blocked: write outside sandbox
fs.write("/home/user/important_file.txt", "malicious content")
```

---

## What Makes This Interesting

This isn't just "chat with tools." It's a carefully designed system with:

**Sandboxing:**
Tools are constrained by a jail model. The agent can read files, run code, and browse the web, but within strict boundaries.

**Observability:**
Every tool call is recorded as an event. You can replay exactly what the agent did and debug why it succeeded or failed.

**Sub-agent delegation:**
The parent agent can spawn focused sub-agents for narrower tasks. Depth is limited to avoid unbounded recursion.

**Effort budgeting:**
The same pipeline handles different effort levels. The main difference is the token budget.

**Event-sourced runs:**
Runs are durable and recoverable. The frontend can reconnect and replay from the last event ID.

This constraint-driven design is what makes the project interesting. It's not about using the latest framework — it's about building a practical, observable, local agent system from first principles.
