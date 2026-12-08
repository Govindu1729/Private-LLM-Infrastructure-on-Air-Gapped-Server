# Architecture

## Overview

Flair2 is built around a core principle: **the backend owns state, the model is stateless**. This separation makes the system easier to reason about, debug, and extend.

```mermaid
flowchart TB
    subgraph Frontend["🌐 Frontend Layer"]
        Browser[Browser]
        React[React + Vite<br/>:5173]
    end
    
    subgraph Backend["⚡ Backend Layer"]
        FastAPI[FastAPI<br/>:8003]
        SQLite[(SQLite)]
        Events[Run Events]
        Tools[Tool Dispatcher]
    end
    
    subgraph Inference["🤖 Inference Layer"]
        vLLM[vLLM<br/>:8002]
        GPUs[2× L40S GPUs]
    end
    
    subgraph Tools["🔧 Tool Layer"]
        FS[Filesystem]
        PY[Python Exec]
        WEB[Web Access]
        MEM[Memory]
        AGENT[Sub-Agents]
    end
    
    Browser -->|HTTP + SSE| React
    React -->|Proxy /api/*| FastAPI
    FastAPI -->|OpenAI API| vLLM
    vLLM --> GPUs
    FastAPI --> SQLite
    FastAPI --> Events
    FastAPI --> Tools
    Tools --> FS
    Tools --> PY
    Tools --> WEB
    Tools --> MEM
    Tools --> AGENT
    
    style Frontend fill:#e3f2fd
    style Backend fill:#fff3e0
    style Inference fill:#f3e5f5
    style Tools fill:#e8f5e9
```

---

## System Components

### Frontend: React + Vite

**Purpose:** User-facing chat interface and agent monitoring dashboard.

**Responsibilities:**
- Send chat messages and start agent runs
- Stream backend events via Server-Sent Events (SSE)
- Display tool calls, reasoning blocks, and markdown
- Render code blocks with syntax highlighting
- Show streaming progress and token usage
- Provide a prompt minimap for long conversations
- Preview generated artifacts
- Navigate conversation history

**Design philosophy:** The frontend is intentionally a **thin client**. It renders events from the backend and provides a clean interface for interacting with the agent. Business logic remains server-side.

**Key technologies:**
- React 19 for component architecture
- Vite for fast development and HMR
- TypeScript for type safety
- Server-Sent Events for streaming

---

### Backend: FastAPI

**Purpose:** Core control plane and state owner.

**Responsibilities:**
- Manage conversations and message history
- Create and track agent runs (event-sourced)
- Call the local vLLM server via OpenAI-compatible API
- Parse streamed model output and detect tool calls
- Dispatch tool execution with sandboxing
- Record run events for observability
- Enforce effort-based token budgets
- Manage memory and conversation summaries
- Handle outbound proxy environment variables

**Design philosophy:** The backend is the **owner of system state**. Conversations, runs, tool calls, and events are all stored here. The model server is treated as a stateless inference service.

**Key technologies:**
- FastAPI for async web framework
- Python asyncio for concurrent operations
- SQLite for persistence
- Server-Sent Events for streaming to frontend

---

### Inference: vLLM

**Purpose:** Serve the large language model locally.

**Characteristics:**
- Serves Qwen3.8-27B-FP8 (32K context window)
- Uses tensor parallelism across two NVIDIA L40S GPUs
- Exposes an OpenAI-compatible API (`/v1/chat/completions`)
- Remains **stateless** with respect to conversations

**Why vLLM?**
vLLM provides high-throughput, efficient inference with tensor parallelism. It's production-ready and supports the OpenAI API format, making it easy to integrate.

**Why stateless?**
By treating vLLM as a stateless inference service, we avoid tight coupling between inference and application logic. Conversations are reconstructed from stored messages on each turn. This makes the system easier to recover, audit, and extend.

---

### Database: SQLite

**Purpose:** Local persistence layer for all application state.

**Major tables:**
- `conversations` — Chat session metadata
- `messages` — User and assistant messages
- `runs` — Agent run metadata (goal, status, token budget)
- `run_events` — Append-only event log for each run
- `jobs` — Background job tracking
- `memories` — Persistent memory storage
- `conversation_summaries` — Auto-generated summaries

**Why SQLite?**
SQLite is serverless, file-based, and requires no external dependencies. For a local, single-user system, it's perfect. No need for PostgreSQL or Redis complexity.

---

### Tool Layer

**Purpose:** Provide controlled, sandboxed capabilities to the agent.

**Tool categories:**
- **Filesystem:** Read files, list directories, search text (jail-restricted)
- **Python execution:** Run code snippets and capture output
- **Notebooks:** Execute Jupyter notebooks
- **Web access:** Search, fetch, browse via SOCKS proxy
- **Memory:** Store and recall information across conversations
- **Sub-agents:** Spawn focused agents for narrower tasks

**Security model:**
- Reads are allowed only inside configured **read jails**
- Writes are restricted to the run's own sandbox directory
- Path access is validated before execution via `_resolve_within()`
- The agent cannot freely touch protected research directories

This design allows the agent to be useful without giving it unrestricted filesystem access.

---

## Data Flow

### How a Chat Request Works

```mermaid
sequenceDiagram
    participant User
    participant Frontend
    participant Backend
    participant vLLM
    
    User->>Frontend: Send message
    Frontend->>Backend: POST /api/chat
    Backend->>Backend: Store user message
    Backend->>Backend: Select effort budget
    Backend->>vLLM: Stream completion request
    
    loop Tool calling loop
        vLLM-->>Backend: Stream tokens / tool call
        Backend->>Backend: Parse tool call
        Backend->>Backend: Execute tool
        Backend->>vLLM: Append tool result
        vLLM-->>Backend: Continue reasoning
    end
    
    vLLM-->>Backend: Final response
    Backend->>Backend: Store assistant message
    Backend-->>Frontend: Stream response (SSE)
    Frontend-->>User: Display response
```

**Step-by-step:**
1. User sends a message in the chat interface
2. Frontend POSTs to backend with conversation history
3. Backend stores the user message in SQLite
4. Effort router selects a token budget (low/medium/high/ultra)
5. Backend streams a request to vLLM with tool definitions
6. Backend parses streamed model deltas
7. If model requests a tool call:
   - Backend executes the tool (with sandboxing)
   - Tool result is appended to conversation
   - Model continues reasoning with the result
8. Final response is saved to database
9. Response is streamed back to frontend via SSE
10. Frontend renders the response in real-time

This loop allows the agent to perform **multi-step work** instead of only producing one-shot text.

---

### How an Agent Run Works

Agent runs are more structured than simple chat turns. They are **event-sourced**, meaning every meaningful step is recorded as an append-only event.

```mermaid
sequenceDiagram
    participant User
    participant Frontend
    participant Backend
    participant Worker
    participant vLLM
    participant Tools
    
    User->>Frontend: Create run with goal
    Frontend->>Backend: POST /api/runs
    Backend->>Backend: Insert run row
    Backend->>Worker: Start background job
    
    loop Agent loop
        Worker->>vLLM: Request next step
        vLLM-->>Worker: Tool call or final answer
        Worker->>Backend: Append run_event
        Backend-->>Frontend: SSE: new event
        
        alt Tool call
            Worker->>Tools: Execute tool
            Tools-->>Worker: Tool result
            Worker->>Backend: Append tool_result event
            Backend-->>Frontend: SSE: tool result
        else Final answer
            Worker->>Backend: Mark run completed
            Backend-->>Frontend: SSE: done
        end
    end
```

**Event types recorded:**
- `turn_started` — Run begins
- `tool_call` — Model requested a tool
- `tool_result` — Tool execution completed
- `token` — Model generated text
- `turn_completed` — Run finished successfully
- `turn_failed` — Run failed with error

**Why event-sourced?**
This is one of the most valuable architectural decisions in the project. Instead of asking "What did the agent do?", you can query "What exact sequence of events happened during this run?"

This makes the system much easier to debug. For agent systems, this kind of observability is **essential**.

**Reconnect and replay:**
If the frontend disconnects (network issue, browser refresh), it can reconnect and replay events from the last event ID. The run is durable and recoverable.

---

## Design Principles

### Backend owns state

The model does not own conversation state, run state, or tool state. The backend owns these.

This makes the system easier to recover, audit, and extend. If vLLM crashes or restarts, the backend can resume from where it left off.

---

### vLLM remains stateless

The model server is treated as an inference service. Conversations are reconstructed from stored messages on each turn.

This avoids tight coupling between inference and application logic. You could swap vLLM for llama.cpp or a different model without changing the backend.

---

### Runs are event-sourced

Agent behavior is stored as an append-only sequence of events. This enables:
- Replay for debugging
- Reconnect and resume on disconnect
- Analytics over run behavior
- Audit trail of every decision

---

### Tools are controlled functions

Tools are not arbitrary shell access. They are mediated through a controlled layer with:
- Path validation
- Sandboxing
- Jail restrictions
- Error handling

This prevents the agent from accidentally (or intentionally) accessing sensitive files or breaking the system.

---

### Frontend stays thin

The frontend focuses on rendering and interaction. Business logic remains in the backend.

This makes the frontend easier to maintain and test. You could build a mobile app or CLI that talks to the same backend API.

---

### Effort is a budget, not a mode

The same pipeline handles different effort levels. The main difference is the token budget.

This keeps the system simple. There's no separate "simple mode" vs "complex mode" codepath.

---

## Technology Choices

| Layer | Technology | Why? |
|-------|-----------|------|
| **Model serving** | vLLM | High-throughput, tensor parallelism, OpenAI API |
| **Language model** | Qwen3.8-27B-FP8 | Strong reasoning, 32K context, FP8 quantization |
| **GPU hardware** | NVIDIA L40S | 46GB VRAM, good for local LLM inference |
| **Backend framework** | FastAPI | Async-native, fast, great DX |
| **Programming language** | Python | LLM ecosystem, async support |
| **Database** | SQLite | Serverless, file-based, zero config |
| **Frontend** | React | Component architecture, ecosystem |
| **Frontend tooling** | Vite | Fast HMR, modern DX |
| **Streaming** | Server-Sent Events | Simpler than WebSockets, works with HTTP |
| **Async runtime** | Python asyncio | Built-in, no extra deps |
| **Web access** | Requests + Playwright | Standard libraries, proxy support |
| **Networking** | SOCKS proxy | Controlled egress for air-gapped environment |
| **Persistence** | Event-sourced runs | Observability, debugging, replay |

---

## What Makes This Interesting

This isn't just "chat with a local model." It's a complete agent platform built under real constraints:

- **Air-gapped networking** — No Docker, no package managers, no unrestricted internet
- **Event-sourced architecture** — Every agent step is recorded and replayable
- **Sandboxed tools** — The agent can read files, run code, browse the web, but within strict boundaries
- **Sub-agent delegation** — The parent agent can spawn focused sub-agents for narrower tasks
- **Effort-based token budgeting** — The system classifies prompts and allocates token budgets accordingly
- **Full observability** — You can inspect exactly what the agent did, what tools it called, and why it succeeded or failed

This constraint-driven design is what makes the project interesting. It's not about using the latest framework — it's about building a practical, observable, local agent system from first principles.
