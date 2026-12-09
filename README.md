# Qwen Local AI Agent

A self-hosted, privacy-first AI agent platform running on dual NVIDIA L40S GPUs. Event-sourced runs, sandboxed tools, air-gapped deployment, local LLM inference.

## What is this?

**Flair2 Local AI Agent** is a complete, local AI agent system that can chat, reason, call tools, execute code, browse the web through a controlled proxy, delegate work to sub-agents, and maintain durable history — all without relying on external hosted AI services.

The system runs a large language model locally using **vLLM** across two **NVIDIA L40S** GPUs with tensor parallelism. The model is treated as a stateless reasoning engine, while the backend owns all application state.

```mermaid
flowchart TD
    Browser[Browser / React UI] -->|HTTP + SSE| Vite[Vite Dev Server :5173]
    Vite -->|Proxy API| Backend[FastAPI Backend :8003]
    Backend -->|OpenAI API| VLLM[vLLM :8002]
    VLLM --> GPUs[2x NVIDIA L40S]
    Backend --> DB[(SQLite)]
    Backend --> Tools[Tool Layer]
    
    style Browser fill:#e1f5fe
    style Backend fill:#fff3e0
    style VLLM fill:#f3e5f5
    style DB fill:#e8f5e9
```

## Quick overview

| Component | Details |
|-----------|---------|
| **Model** | Qwen3.8-27B-FP8 (32K context) |
| **Inference** | vLLM 0.27.1, tensor parallelism |
| **GPUs** | 2× NVIDIA L40S (46 GB each) |
| **Backend** | FastAPI + Python asyncio |
| **Frontend** | React + Vite + TypeScript |
| **Database** | SQLite (event-sourced runs) |
| **Networking** | Air-gapped with SOCKS proxy egress |
| **OS** | Ubuntu 22.04 LTS |

## Documentation

This repository doubles as an architectural showcase and knowledge base. Each document covers a piece of the story.

| Document | What you'll learn |
|----------|-------------------|
| [Architecture](docs/ARCHITECTURE.md) | System design, data flow, why the backend owns state |
| [History](docs/HISTORY.md) | How the project evolved from bare chat to a full agent platform |
| [Roadmap](docs/ROADMAP.md) | Open questions, limitations, and next steps |
| [Engineering Challenges](docs/ENGINEERING-CHALLENGES.md) | Air-gapped networking, tool-calling bugs, dependency constraints |
| [Tools & Capabilities](docs/TOOLS-AND-CAPABILITIES.md) | What the agent can do, sandboxing, effort budgets |
| [Deployment](docs/DEPLOYMENT.md) | Runtime stack, ports, startup sequence |
| [Qwen4 Migration](docs/QWEN4-MIGRATION.md) | Air-gapped llama.cpp compilation, GLIBC workaround |

## Constraints

Most AI agent systems assume easy access to cloud APIs, Docker, and unrestricted internet. This project was built under the opposite constraints:

- No hosted LLM APIs
- Air-gapped networking (SOCKS proxy only)
- No Docker, Conda, Slurm, or `sudo`
- User-space-only installation
- Pre-staged frontend dependencies
- CUDA/driver compatibility constraints

These constraints made the project harder — but also more interesting. Instead of stitching together a high-level agent framework, this is a practical local agent stack built from first principles.

## Repository structure

```
private-llm/
├── backend/          # FastAPI application + llama.cpp control scripts
│   ├── main.py       # App shell, includes modular route files
│   ├── agent.py      # Agent runtime, tool dispatch, effort router
│   ├── lib.py        # Config, DB, tools, schemas
│   ├── agent_api.py  # Native tool-calling endpoint against llama.cpp
│   ├── files_api.py  # Upload + profile CSV/Excel/PDF
│   ├── tools_api.py  # Tool discovery + Python sandbox exec
│   ├── ui_api.py     # Model + system metadata endpoints
│   ├── routes.py     # Legacy /chat + /runs endpoints
│   ├── run_events.py # Event-sourced run storage (SQLite)
│   ├── model_router.py # Effort-budget selection
│   └── llama/        # Start/stop scripts for llama.cpp on GPU 0
├── frontend/         # React + Vite (paper-and-ink UI)
│   ├── src/
│   │   ├── App.jsx         # Root component, settings, command palette
│   │   ├── Thread.tsx      # Message rendering + streaming parser
│   │   ├── ChatComposer.tsx # Input, bench, data upload tray
│   │   ├── Artifacts.tsx   # HTML/SVG artifact side panel
│   │   ├── RunInspector.tsx # Event replay for agent runs
│   │   ├── Markdown.tsx    # Custom markdown renderer
│   │   ├── lib.ts          # API client, retry, token handling
│   │   ├── store.ts        # Zustand-like state
│   │   └── index.css       # Paper-and-ink styles
│   ├── vite.flair.config.js # Vite config with token injection
│   └── vite.config.ts       # Fallback Vite config
├── docs/             # Architecture, history, roadmap, migration notes
├── deploy.sh         # rsync script for Flair2 deployment
├── .env.example      # Documented environment variables
├── LICENSE
└── README.md         # You are here
```

## License

MIT License. See [LICENSE](./LICENSE).

---

Built with constraints. Designed for observability. Running locally.