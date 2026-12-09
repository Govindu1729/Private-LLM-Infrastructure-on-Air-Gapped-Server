"""
lib.py — config, DB, effort router, tools, schemas
"""
import base64
import json
import mimetypes
import re
import shutil
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import tiktoken
import requests
from pydantic import BaseModel
import os
import time
import os

# Set to True to skip TLS verification (needed behind IIT-GN MITM proxy)
_INSECURE_SSL = True

# SOCKS5 proxy through the user's Mac (IIT-GN FortiGate bypass).
# Set the env var SOCKS_PROXY=socks5h://localhost:1080 to enable.
import os as _os_proxy
_SOCKS = _os_proxy.environ.get("SOCKS_PROXY", "")
if _SOCKS:
    _PROXY_DICT = {"http": _SOCKS, "https": _SOCKS}
    # requests needs PySocks to handle socks5h:// URLs
    try:
        import socks  # noqa: F401  (forces PySocks import for requests)
    except ImportError:
        print("[warn] PySocks not installed — pip install PySocks", file=__import__("sys").stderr)
        _PROXY_DICT = {}
else:
    _PROXY_DICT = {}

def _rq_proxies():
    return _PROXY_DICT if _PROXY_DICT else None


# IIT-GN captive portal session cookie (browser-extracted).
# Stored at ~/.config/qwen-agent/proxy_cookie.txt as a single Cookie header value.
try:
    _COOKIE_FILE = Path.home() / ".config" / "qwen-agent" / "proxy_cookie.txt"
    _PROXY_COOKIE = _COOKIE_FILE.read_text().strip() if _COOKIE_FILE.exists() else ""
except Exception:
    _PROXY_COOKIE = ""


# Silence the warning spam from unverified HTTPS (IIT-GN proxy presents a
# *.iitgn.ac.in cert for every host; verification is impossible behind it).
import warnings as _warn_ssl
try:
    from urllib3.exceptions import InsecureRequestWarning as _IRW
    _warn_ssl.simplefilter("ignore", _IRW)
except Exception:
    pass
_warn_ssl.filterwarnings("ignore", message="Unverified HTTPS request")

VLLM_URL = "http://localhost:8002/v1/chat/completions"


MODEL = "/data/govindu.srimaan/summer-project/models/Qwen3.8-27B-FP8"


DATA_DIR = Path("/data/govindu.srimaan/summer-project/agent/data")


DB_PATH = DATA_DIR / "chat_history.db"

# NEW — resource + runs roots for later phases. Not used in Phase 0/1 yet,
# but declared so Phase 2 doesn't have to move the constants.


PROJECT_ROOT = Path("/data/govindu.srimaan/summer-project")


RESOURCES_DIR = PROJECT_ROOT / "agent" / "resources"
RESOURCES_RAW_DIR = RESOURCES_DIR / "raw"


RUNS_DIR = PROJECT_ROOT / "agent" / "runs"

# NEW — CPU-only default. Set to "0" or "1" later to enable GPU experiments.
# Not consulted in Phase 0/1; declared for Phase 2.


AGENT_GPU_DEVICE = None


# ── Database ─────────────────────────────────────────────────


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    conn = get_db()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            reasoning TEXT,
            created_at TEXT NOT NULL,

            FOREIGN KEY (conversation_id)
                REFERENCES conversations(id)
                ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY,
            conversation_id INTEGER,
            goal TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            effort TEXT,
            max_tool_calls INTEGER,
            tool_calls_made INTEGER DEFAULT 0,
            final_answer TEXT,
            error TEXT
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS run_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_run_events_run_seq
        ON run_events(run_id, seq)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY,
            notebook_path TEXT NOT NULL,
            output_path TEXT,
            params_json TEXT,
            status TEXT NOT NULL,
            pid INTEGER,
            started_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_cell INTEGER DEFAULT 0,
            error TEXT
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL UNIQUE,
            value TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversation_summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            turn_start INTEGER NOT NULL,
            turn_end INTEGER NOT NULL,
            summary TEXT NOT NULL,
            keywords TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id)
                ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_summaries_conv
        ON conversation_summaries(conversation_id, turn_start)
    """)

    conn.commit()
    conn.close()


init_db()


# ── Effort router ────────────────────────────────────────────
#
# Phase 1 replaces the keyword-bag classifier with a scored
# router. Three signals:
#   1. prompt length (tiktoken)
#   2. weighted intent categories (regex scores)
#   3. conversation depth
#
# Output is a *bundle*: every knob the request needs, so the
# rest of the backend never has to re-derive effort.

# tiktoken is used only for prompt sizing. The Qwen tokenizer is
# not exposed via tiktoken; cl100k_base is a good proxy for token
# counts — within ~5–10% of the Qwen tokenizer for prose/code.
try:
    _ENC = tiktoken.get_encoding("cl100k_base")
except Exception:
    _ENC = None


def _count_tokens(text: str) -> int:
    if not text:
        return 0
    if _ENC is None:
        # Fallback: ~4 chars/token. Only used if tiktoken fails to load.
        return max(1, len(text) // 4)
    return len(_ENC.encode(text))


# Weighted intent categories. Each pattern contributes its weight
# once if it matches. Sum > threshold → category wins.


_INTENT_PATTERNS = {
    "research": [
        (r"\bprove\b", 3),
        (r"\bderive\b", 3),
        (r"\brigorous(ly)?\b", 2),
        (r"\banalysis\b", 1),
        (r"\bdeep research\b", 4),
        (r"\bliterature\b", 1),
        (r"\bpaper\b", 1),
        (r"\bexperiment\b", 2),
        (r"\bevaluate\b", 2),
        (r"\bbenchmark\b", 2),
        (r"\bprivacy\b", 2),
        (r"\bdifferential privacy\b", 4),
        (r"\bmembership inference\b", 4),
        (r"\bmodel inversion\b", 4),
        (r"\bunlearning\b", 3),
    ],
    "code": [
        (r"\bimplement\b", 2),
        (r"\bdebug\b", 2),
        (r"\brefactor\b", 2),
        (r"\balgorithm\b", 2),
        (r"\bcomplexity\b", 2),
        (r"\bcuda\b", 3),
        (r"\bkernel\b", 3),
        (r"\bpytorch\b", 2),
        (r"\bnumpy\b", 2),
        (r"```", 2),                # fenced code block
        (r"\bdeadlock\b", 3),
        (r"\brace condition\b", 3),
        (r"\bdistributed\b", 2),
        (r"\bsystem design\b", 3),
    ],
    "math": [
        (r"\btheorem\b", 3),
        (r"\blemma\b", 3),
        (r"\bproof\b", 3),
        (r"\bequation\b", 2),
        (r"\bintegral\b", 2),
        (r"\bderivative\b", 2),
        (r"\$\$", 2),               # display math
        (r"\\\(", 2),               # inline math delimiter
    ],
    "trivial": [
        (r"^\s*(hi|hello|hey|yo|sup)\b", 5),
        (r"^\s*(thanks|thank you|ty)\b", 5),
        (r"^\s*(ok|okay|cool|nice)\b", 4),
        (r"\bwhat('s| is) your name\b", 5),
    ],
}


def _score_intents(text: str) -> dict:
    text_l = text.lower()
    scores = {k: 0 for k in _INTENT_PATTERNS}
    for cat, pats in _INTENT_PATTERNS.items():
        for pat, w in pats:
            if re.search(pat, text_l):
                scores[cat] += w
    return scores


# Effort bundles. Every value here is what the request will use.
# These are the knobs the frontend will eventually display.


_EFFORT_BUNDLES = {
    "low": {
        "max_tokens": 4096,
        "enable_thinking": False,
        "reasoning_effort": None,       # ignored when enable_thinking=False
        "temperature": 0.7,
        "top_p": 0.90,
        "top_k": 20,
        "min_p": 0.0,
        "repetition_penalty": 1.00,
    },
    "medium": {
        "max_tokens": 8192,
        "enable_thinking": True,
        "reasoning_effort": "low",
        "temperature": 1.0,             # model default
        "top_p": 0.95,                  # model default
        "top_k": 20,                    # model default
        "min_p": 0.0,
        "repetition_penalty": 1.00,
    },
    "high": {
        "max_tokens": 12288,
        "enable_thinking": True,
        "reasoning_effort": "xhigh",
        "temperature": 1.0,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "repetition_penalty": 1.00,
    },
    "ultra": {
        "max_tokens": 24576,
        "enable_thinking": True,
        "reasoning_effort": "xhigh",
        "temperature": 1.0,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "repetition_penalty": 1.05,
    },
}


_EFFORT_ORDER = ["low", "medium", "high", "ultra"]


def _next_effort(effort: str) -> str | None:
    """Return the next tier up, or None if already at the top."""
    try:
        i = _EFFORT_ORDER.index(effort)
    except ValueError:
        return None
    if i + 1 >= len(_EFFORT_ORDER):
        return None
    return _EFFORT_ORDER[i + 1]


def classify_effort(messages):
    """
    Score the last user message and pick an effort tier.
    Aggressive: errs high when intent is unclear, downgrades only
    for clearly trivial inputs.
    """
    last_user = ""
    for m_ in reversed(messages):
        if isinstance(m_, dict) and m_.get("role") == "user":
            last_user = str(m_.get("content", ""))
            break
    prompt_tokens = _count_tokens(last_user)
    scores = _score_intents(last_user)
    user_turns = sum(1 for m_ in messages
                     if isinstance(m_, dict) and m_.get("role") == "user")
    text_l = last_user.lower()
    reasons = []

    # Trivial guard — only if the message is genuinely short and unmarked
    if scores.get("trivial", 0) >= 4 and prompt_tokens < 25:
        effort = "low"
        reasons.append("trivial prompt")
        bundle = dict(_EFFORT_BUNDLES[effort])
        bundle["effort"] = effort
        bundle["reason"] = ", ".join(reasons)
        bundle["prompt_tokens"] = prompt_tokens
        return bundle

    # Hard escalation markers — always ultra
    ultra_markers = [
        "prove rigorously", "deep research", "step by step proof",
        "analyze this codebase", "large codebase", "comprehensive analysis",
        "exhaustive", "thorough analysis", "benchmark suite", "reproduce",
        "debug this fully", "diagnose", "audit", "forensic",
    ]
    if any(w in text_l for w in ultra_markers):
        effort = "ultra"
        reasons.append("explicit deep-work marker")
        bundle = dict(_EFFORT_BUNDLES[effort])
        bundle["effort"] = effort
        bundle["reason"] = ", ".join(reasons)
        bundle["prompt_tokens"] = prompt_tokens
        return bundle

    # High-intent markers — high at minimum
    high_markers = [
        "code", "implement", "algorithm", "pytorch", "python", "cuda",
        "kernel", "concurrency", "deadlock", "cryptography",
        "differential privacy", "dp-sgd", "membership inference",
        "model inversion", "unlearning", "privacy", "attack",
        "architecture", "system design", "optimize", "benchmark",
        "evaluate", "experiment", "research", "paper", "analysis",
        "compare", "trade-off", "tradeoff", "design", "refactor",
        "bug", "fix", "why is", "explain why", "how does",
    ]
    high_hits = sum(1 for w in high_markers if w in text_l)

    # Token-based escalation
    if prompt_tokens > 800:
        effort = "ultra"
        reasons.append(f"very long prompt ({prompt_tokens} tok)")
    elif prompt_tokens > 300:
        effort = "high"
        reasons.append(f"long prompt ({prompt_tokens} tok)")
    elif prompt_tokens > 80:
        # medium baseline for anything non-trivial
        effort = "medium"
        reasons.append(f"medium prompt ({prompt_tokens} tok)")
    elif high_hits >= 2:
        effort = "high"
        reasons.append(f"high-intent ({high_hits} markers)")
    elif high_hits >= 1:
        effort = "medium"
        reasons.append(f"intent marker ({high_hits})")
    else:
        effort = "medium"
        reasons.append("default")

    # Any single strong code/math keyword forces high
    strong_kw = [
        "implement", "algorithm", "pytorch", "cuda", "kernel",
        "differential privacy", "membership inference", "attack",
        "cryptography", "prove", "derive",
    ]
    if any(w in text_l for w in strong_kw) and effort in ("low", "medium"):
        effort = "high"
        reasons.append("strong keyword")

    # Conversation depth — bump one tier if already long
    if user_turns >= 6 and effort != "ultra":
        idx = _EFFORT_ORDER.index(effort)
        if idx + 1 < len(_EFFORT_ORDER):
            effort = _EFFORT_ORDER[idx + 1]
            reasons.append(f"deep conversation ({user_turns} turns)")

    # Intent scores from the pre-existing _score_intents()
    if scores.get("research", 0) >= 4 or scores.get("math", 0) >= 4:
        if effort in ("low", "medium"):
            effort = "high"
            reasons.append("research/math intent")

    bundle = dict(_EFFORT_BUNDLES[effort])
    bundle["effort"] = effort
    bundle["reason"] = ", ".join(reasons)
    bundle["prompt_tokens"] = prompt_tokens
    return bundle



class ChatRequest(BaseModel):
    messages: list[dict]
    conversation_id: int | None = None
    effort: str = "auto"
    agent: bool = False
    web: bool = False

# ── Helpers ──────────────────────────────────────────────────


def now():
    return datetime.now(timezone.utc).isoformat()


def create_conversation(title: str):
    conn = get_db()
    cursor = conn.execute(
        "INSERT INTO conversations (title, created_at) VALUES (?, ?)",
        (title, now()),
    )
    conversation_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return conversation_id


def save_message(conversation_id, role, content, reasoning=None):
    conn = get_db()
    conn.execute(
        """
        INSERT INTO messages
            (conversation_id, role, content, reasoning, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (conversation_id, role, content, reasoning, now()),
    )
    conn.commit()
    conn.close()


# ── Routes ───────────────────────────────────────────────────


READ_JAILS = [
    Path("/data/govindu.srimaan/summer-project"),
    Path("/home/govindu.srimaan/project"),
]


WRITE_JAIL = Path("/data/govindu.srimaan/summer-project/agent/runs")

# Additional write targets the agent is allowed to modify (Option C).
# Writes into these are gated by WRITE_DENY_PARTS and WRITE_DENY_EXTS.


EXTRA_WRITE_JAILS = [
    Path("/home/govindu.srimaan/project"),
]

# Subdirectories under any write jail that are DENIED for writes.
# Reads are still allowed; only mutations are blocked.


WRITE_DENY_PARTS = {"data", "experiments", "project", ".ipynb_checkpoints", "__pycache__"}

# Extensions that are DENIED for writes, everywhere.


WRITE_DENY_EXTS = {
    ".pt", ".pth", ".ckpt", ".safetensors", ".bin", ".h5", ".pb",
    ".tar", ".gz", ".zip", ".7z", ".rar",
}

# Paths that are always denied for reads, even inside a jail.


READ_DENY_PARTS = {
    ".ssh", ".config", ".cache", ".git",
    "__pycache__", ".ipynb_checkpoints",
}

# Extensions we refuse to slurp as text. The agent gets metadata instead.


BINARY_READ_DENY = {
    ".pth", ".pt", ".ckpt", ".safetensors", ".bin", ".h5", ".pb",
    ".tar", ".gz", ".zip", ".7z", ".rar",
    ".mp4", ".mov", ".avi", ".mkv", ".mp3", ".wav", ".flac",
    ".so", ".dylib", ".dll",
}

# Image extensions we DO allow the VL model to see.


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


MAX_IMAGE_BYTES = 8 * 1024 * 1024          # 8 MB per image


MAX_IMAGES_PER_CALL = 4

# Text read cap.


MAX_TEXT_BYTES = 512 * 1024                # 256 KB

# Notebook slicing defaults.


NB_DEFAULT_CELLS = 30                      # cells per read_notebook call


NB_MAX_CELL_CHARS = 12000                   # truncate a single cell's source


NB_OUTPUT_CHARS = 3000                     # truncate a cell's combined output


def _resolve_within(path_str: str, jails: list[Path]) -> Path | None:
    """
    Resolve path_str and confirm it lives under one of the jails.
    Returns the resolved Path, or None if the path escapes.
    Symlinks are followed and re-checked.
    """
    try:
        p = Path(path_str).expanduser().resolve()
    except Exception:
        return None

    for jail in jails:
        try:
            jail_r = jail.resolve()
        except Exception:
            continue
        try:
            p.relative_to(jail_r)
        except ValueError:
            continue
        # Deny-list check on parts
        if any(part in READ_DENY_PARTS for part in p.parts):
            return None
        return p
    return None


def _classify(path: Path) -> str:
    """Very small MIME-family classifier, no external deps."""
    ext = path.suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in BINARY_READ_DENY:
        return "binary_deny"
    if ext == ".ipynb":
        return "notebook"
    if ext in {".py", ".md", ".txt", ".json", ".csv", ".log", ".yaml", ".yml",
               ".toml", ".ini", ".cfg", ".html", ".xml", ".js", ".ts", ".jsx",
               ".tsx", ".css", ".sh", ".rst", ".tex"}:
        return "text"
    return "unknown"


# ── Tool: fs.tree ────────────────────────────────────────────


def tool_fs_tree(path: str, depth=2, max_nodes=80) -> dict:
    """
    Directory tree, filtered: only text / notebook / image / dir entries.
    Binary weights and archives are elided with a size marker.
    """
    # Defensive coercion — the model sometimes sends these as strings.
    try:
        depth = int(depth)
    except (TypeError, ValueError):
        depth = 2
    depth = min(depth, 2)   # hard cap — no more depth-10 blowups
    try:
        max_nodes = int(max_nodes)
    except (TypeError, ValueError):
        max_nodes = 400
    root = _resolve_within(path, READ_JAILS)
    if root is None:
        return {"ok": False, "error": "path not allowed"}
    if not root.exists():
        return {"ok": False, "error": "path does not exist"}

    nodes = []
    truncated = False

    def walk(p: Path, d: int, prefix: str):
        nonlocal truncated
        if truncated:
            return
        if d > depth:
            return
        try:
            entries = sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name))
        except PermissionError:
            return
        for e in entries:
            if truncated:
                return
            if any(part in READ_DENY_PARTS for part in e.parts):
                continue
            try:
                rel = e.relative_to(root)
            except ValueError:
                continue
            kind = "dir" if e.is_dir() else _classify(e)
            size = None if e.is_dir() else e.stat().st_size
            nodes.append({
                "path": str(rel),
                "kind": kind,
                "size": size,
            })
            if len(nodes) >= max_nodes:
                truncated = True
                return
            if e.is_dir():
                walk(e, d + 1, prefix + "  ")

    walk(root, 1, "")

    return {
        "ok": True,
        "root": str(root),
        "depth": depth,
        "nodes": nodes,
        "truncated": truncated,
        "node_count": len(nodes),
    }


# ── Tool: fs.list ────────────────────────────────────────────


def tool_fs_list(path: str, limit=300) -> dict:
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 300
    root = _resolve_within(path, READ_JAILS)
    if root is None or not root.is_dir():
        return {"ok": False, "error": "not a directory or not allowed"}

    out = []
    for e in sorted(root.iterdir()):
        if any(part in READ_DENY_PARTS for part in e.parts):
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        out.append({
            "name": e.name,
            "kind": "dir" if e.is_dir() else _classify(e),
            "size": None if e.is_dir() else st.st_size,
            "mtime": int(st.st_mtime),
        })
        if len(out) >= limit:
            break

    return {"ok": True, "path": str(root), "entries": out, "truncated": len(out) >= limit}


# ── Tool: fs.stat ────────────────────────────────────────────


def tool_fs_stat(path: str) -> dict:
    p = _resolve_within(path, READ_JAILS)
    if p is None or not p.exists():
        return {"ok": False, "error": "not found or not allowed"}
    st = p.stat()
    return {
        "ok": True,
        "path": str(p),
        "kind": "dir" if p.is_dir() else _classify(p),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "mime": mimetypes.guess_type(str(p))[0],
    }


# ── Tool: fs.read_text ───────────────────────────────────────


def tool_fs_read_text(path: str, max_bytes=MAX_TEXT_BYTES) -> dict:
    try:
        max_bytes = int(max_bytes)
    except (TypeError, ValueError):
        max_bytes = MAX_TEXT_BYTES
    p = _resolve_within(path, READ_JAILS)
    if p is None or not p.is_file():
        return {"ok": False, "error": "not a file or not allowed"}
    kind = _classify(p)
    if kind == "binary_deny":
        return {"ok": False, "error": f"refusing to read {p.suffix} as text"}
    if kind == "image":
        return {"ok": False, "error": "use fs.read_image for images"}

    with open(p, "rb") as f:
        raw = f.read(max_bytes)
    truncated = p.stat().st_size > max_bytes
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")

    return {
        "ok": True,
        "path": str(p),
        "text": text,
        "truncated": truncated,
        "bytes_read": len(raw),
        "bytes_total": p.stat().st_size,
    }


# ── Tool: fs.read_image ──────────────────────────────────────


def tool_fs_read_image(path: str) -> dict:
    """
    Returns base64 + mime. The agent loop turns this into an
    OpenAI multimodal content block for the VL model.
    """
    p = _resolve_within(path, READ_JAILS)
    if p is None or not p.is_file():
        return {"ok": False, "error": "not a file or not allowed"}
    ext = p.suffix.lower()
    if ext not in IMAGE_EXTS:
        return {"ok": False, "error": f"unsupported image extension {ext}"}
    size = p.stat().st_size
    if size > MAX_IMAGE_BYTES:
        return {"ok": False, "error": f"image too large ({size} bytes; cap {MAX_IMAGE_BYTES})"}

    with open(p, "rb") as f:
        raw = f.read()
    mime = mimetypes.guess_type(str(p))[0] or f"image/{ext.lstrip('.')}"
    return {
        "ok": True,
        "path": str(p),
        "mime": mime,
        "bytes": size,
        "data_url": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii"),
    }


# ── Tool: fs.read_notebook ───────────────────────────────────


def _nb_cell_summary(cell: dict, index: int) -> dict:
    src = "".join(cell.get("source", []))
    if len(src) > NB_MAX_CELL_CHARS:
        src = src[:NB_MAX_CELL_CHARS] + f"\n... [truncated {len(src)-NB_MAX_CELL_CHARS} chars]"

    out_blobs = []
    for o in cell.get("outputs", []) or []:
        otype = o.get("output_type")
        if otype == "stream":
            text = "".join(o.get("text", []))
            out_blobs.append({"kind": "stream", "name": o.get("name", "stdout"),
                              "text": text[:NB_OUTPUT_CHARS]})
        elif otype in ("execute_result", "display_data"):
            data = o.get("data", {}) or {}
            if "text/plain" in data:
                t = "".join(data["text/plain"])
                out_blobs.append({"kind": "result", "text": t[:NB_OUTPUT_CHARS]})
            elif "image/png" in data:
                out_blobs.append({"kind": "image_png_b64",
                                  "data": "".join(data["image/png"])[:NB_OUTPUT_CHARS]})
        elif otype == "error":
            out_blobs.append({
                "kind": "error",
                "ename": o.get("ename"),
                "evalue": o.get("evalue"),
                "traceback": "".join(o.get("traceback", []))[:NB_OUTPUT_CHARS],
            })

    return {
        "i": index,
        "type": cell.get("cell_type"),
        "source": src,
        "outputs": out_blobs,
    }


def tool_fs_read_notebook(path, start=0, count=NB_DEFAULT_CELLS) -> dict:
    """
    Return a slice of notebook cells. Strings passed for start/count
    (common from the model) are coerced to ints defensively.
    """
    try:
        start = int(start)
    except (TypeError, ValueError):
        start = 0
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = NB_DEFAULT_CELLS
    if start < 0:
        start = 0
    if count <= 0:
        count = NB_DEFAULT_CELLS

    p2 = _resolve_within(path, READ_JAILS)
    if p2 is None or p2.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    with open(p2, "r", encoding="utf-8", errors="replace") as f:
        nb = json.load(f)

    cells = nb.get("cells", [])
    total = len(cells)
    end = min(start + count, total)
    sliced = [_nb_cell_summary(cells[i], i) for i in range(start, end)]

    return {
        "ok": True,
        "path": str(p2),
        "total_cells": total,
        "start": start,
        "end": end,
        "cells": sliced,
        "has_more": end < total,
    }


# ── Tool: fs.search ──────────────────────────────────────────


def tool_fs_search(pattern: str, root: str, glob: str = "**/*", max_hits=100) -> dict:
    try:
        max_hits = int(max_hits)
    except (TypeError, ValueError):
        max_hits = 100
    """
    Regex search across text files under root. Skips binary extensions.
    """
    import re
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return {"ok": False, "error": f"bad regex: {e}"}

    base = _resolve_within(root, READ_JAILS)
    if base is None:
        return {"ok": False, "error": "root not allowed"}

    hits = []
    for f in base.glob(glob):
        if len(hits) >= max_hits:
            break
        if not f.is_file():
            continue
        if any(part in READ_DENY_PARTS for part in f.parts):
            continue
        if _classify(f) not in ("text", "notebook"):
            continue
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                for lineno, line in enumerate(fh, 1):
                    if rx.search(line):
                        hits.append({
                            "path": str(f),
                            "line": lineno,
                            "text": line.rstrip()[:300],
                        })
                        if len(hits) >= max_hits:
                            break
        except OSError:
            continue

    return {"ok": True, "pattern": pattern, "root": str(base),
            "hits": hits, "truncated": len(hits) >= max_hits}


# ── Tool: fs.write_text / fs.append_text ────────────────────


def _resolve_write(path_str: str, run_id: str) -> Path | None:
    """
    Writes are allowed in:
      1. runs/<run_id>/          — sandbox scratch
      2. /home/govindu.srimaan/project/  — top-level files only,
                                            with deny-lists applied
    """
    from pathlib import Path as _P

    # Normalize the input
    if path_str.startswith("/"):
        p = _P(path_str).expanduser().resolve()
    else:
        # Relative → try ~/project first; fall back to run sandbox
        home = _P("/home/govindu.srimaan/project").resolve()
        p = (home / path_str).resolve()

    # Sandbox jail
    sandbox = (WRITE_JAIL / run_id).resolve()
    try:
        p.relative_to(sandbox)
        return p
    except ValueError:
        pass

    # ~/project jail
    home = _P("/home/govindu.srimaan/project").resolve()
    try:
        rel = p.relative_to(home)
    except ValueError:
        return None

    # Deny-lists checked on the RELATIVE path only — so the jail root
    # itself ("project") isn't mistaken for the forbidden subfolder
    # "~/project/project/".
    for part in rel.parts:
        if part in WRITE_DENY_PARTS:
            return None
    if p.suffix.lower() in WRITE_DENY_EXTS:
        return None

    return p


def tool_fs_write_text(run_id: str, path: str, content: str) -> dict:
    p = _resolve_write(path, run_id)
    if p is None:
        return {"ok": False, "error": "write path escapes run jail"}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(p), "bytes": len(content)}


def tool_fs_append_text(run_id: str, path: str, content: str) -> dict:
    p = _resolve_write(path, run_id)
    if p is None:
        return {"ok": False, "error": "write path escapes run jail"}
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(content)
    return {"ok": True, "path": str(p)}


# ── Tool: py.run ─────────────────────────────────────────────


def tool_py_run(run_id: str, script_path: str, timeout_s=300) -> dict:
    try:
        timeout_s = int(timeout_s)
    except (TypeError, ValueError):
        timeout_s = 300
    """
    Runs a .py file that lives inside runs/<run_id>/.
    GPU is OFF by default (CUDA_VISIBLE_DEVICES='').
    Set AGENT_GPU_DEVICE at the top of main.py to enable later.
    """
    # Accept either sandbox-relative paths OR absolute ~/project paths
    p = _resolve_write(script_path, run_id)
    if p is None:
        # Fall back to read-jail resolution
        p = _resolve_within(script_path, READ_JAILS)
    if p is None or not p.is_file() or p.suffix != ".py":
        return {
            "ok": False,
            "error": "script not found",
            "hint": (
                f"No file at {script_path!r}. You must first create it with "
                "fs.write_text, then call py.run_and_capture on the same path. "
                "Do NOT call py.run_and_capture on a file you have not written."
            ),
            "path_searched": script_path,
        }

    env = os.environ.copy()
    if AGENT_GPU_DEVICE is None:
        env["CUDA_VISIBLE_DEVICES"] = ""
    else:
        env["CUDA_VISIBLE_DEVICES"] = str(AGENT_GPU_DEVICE)
    # Propagate SOCKS proxy so subprocesses using requests reach the internet
    _socks = os.environ.get("SOCKS_PROXY") or os.environ.get("ALL_PROXY")
    if _socks:
        env["HTTP_PROXY"] = _socks
        env["HTTPS_PROXY"] = _socks
        env["ALL_PROXY"] = _socks
        env["http_proxy"] = _socks
        env["https_proxy"] = _socks
        env["all_proxy"] = _socks

    try:
        proc = subprocess.run(
            ["python", str(p)],
            cwd=str(p.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout after {timeout_s}s"}
    except Exception as e:
        return {"ok": False, "error": f"spawn failed: {e}"}

    stderr_txt = proc.stderr or ""
    had_traceback = "Traceback (most recent call last)" in stderr_txt

    return {
        "ok": proc.returncode == 0 and not had_traceback,
        "exit_code": proc.returncode,
        "stdout": proc.stdout[-8000:],
        "stderr": stderr_txt[-4000:],
        "script": str(p),
        "error": "Python exception during execution" if had_traceback else None,
    }


# ── Tool: gpu.status ─────────────────────────────────────────


def tool_py_run_and_capture(run_id: str, script_path: str,
                            timeout_s=300) -> dict:
    """
    Run a Python script and capture any matplotlib/Plotly figures it produces.
    Returns stdout/stderr text PLUS a list of base64-encoded PNG images.
    Use this whenever the task involves plotting or visualization.
    """
    try:
        timeout_s = int(timeout_s)
    except (TypeError, ValueError):
        timeout_s = 300

    # Accept either sandbox-relative paths OR absolute ~/project paths
    p = _resolve_write(script_path, run_id)
    if p is None:
        # Fall back to read-jail resolution
        p = _resolve_within(script_path, READ_JAILS)
    if p is None or not p.is_file() or p.suffix != ".py":
        return {
            "ok": False,
            "error": "script not found",
            "hint": (
                f"No file at {script_path!r}. You must first create it with "
                "fs.write_text, then call py.run_and_capture on the same path. "
                "Do NOT call py.run_and_capture on a file you have not written."
            ),
            "path_searched": script_path,
        }

    # Wrap the script to auto-capture figures at the end.
    # The wrapper imports matplotlib, sets the Agg backend, and dumps
    # every open figure as base64 PNG after the script finishes.
    wrapper = p.parent / f"_wrap_{p.stem}.py"
    wrapper.write_text(
        "import matplotlib\n"
        "matplotlib.use('Agg')\n"
        "import matplotlib.pyplot as plt\n"
        "import base64, io, json, sys, traceback, os\n"
        "\n"
        "_FIGS = []\n"
        "_ORIG_SHOW = plt.show\n"
        "def _capture_show(*a, **k):\n"
        "    for num in plt.get_fignums():\n"
        "        fig = plt.figure(num)\n"
        "        buf = io.BytesIO()\n"
        "        fig.savefig(buf, format='png', bbox_inches='tight', dpi=110)\n"
        "        buf.seek(0)\n"
        "        _FIGS.append(base64.b64encode(buf.read()).decode('ascii'))\n"
        "    plt.close('all')\n"
        "plt.show = _capture_show\n"
        "\n"
        "try:\n"
        f"    _ns = {{'__name__': '__main__', '__file__': {str(p)!r}}}\n"
        f"    exec(compile(open({str(p)!r}).read(), {str(p)!r}, 'exec'), _ns)\n"
        "except SystemExit:\n"
        "    pass\n"
        "except Exception:\n"
        "    traceback.print_exc()\n"
        "\n"
        "_capture_show()\n"
        f"print('__FIGURES__' + json.dumps(_FIGS))\n"
    )

    env = os.environ.copy()
    if AGENT_GPU_DEVICE is None:
        env["CUDA_VISIBLE_DEVICES"] = ""
    else:
        env["CUDA_VISIBLE_DEVICES"] = str(AGENT_GPU_DEVICE)
    # Propagate SOCKS proxy so subprocesses using requests reach the internet
    _socks = os.environ.get("SOCKS_PROXY") or os.environ.get("ALL_PROXY")
    if _socks:
        env["HTTP_PROXY"] = _socks
        env["HTTPS_PROXY"] = _socks
        env["ALL_PROXY"] = _socks
        env["http_proxy"] = _socks
        env["https_proxy"] = _socks
        env["all_proxy"] = _socks
    env["MPLBACKEND"] = "Agg"

    try:
        proc = subprocess.run(
            ["python", str(wrapper)],
            cwd=str(p.parent), env=env,
            capture_output=True, text=True, timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout after {timeout_s}s"}
    except Exception as e:
        return {"ok": False, "error": f"spawn failed: {e}"}
    finally:
        try:
            wrapper.unlink()
        except Exception:
            pass

    stdout = proc.stdout
    figures = []
    # Split out the marker line
    for line in stdout.splitlines():
        if line.startswith("__FIGURES__"):
            try:
                figures = json.loads(line[len("__FIGURES__"):])
            except Exception:
                pass
    # Remove the marker from stdout shown to the model
    stdout_clean = "\n".join(
        l for l in stdout.splitlines() if not l.startswith("__FIGURES__")
    )

    # A traceback in stderr means the code failed even though the
    # wrapper exits 0. Detect it and mark ok=False so the model knows
    # to fix the code instead of assuming success.
    stderr_txt = proc.stderr or ""
    had_traceback = "Traceback (most recent call last)" in stderr_txt

    return {
        "ok": proc.returncode == 0 and not had_traceback,
        "exit_code": proc.returncode,
        "stdout": stdout_clean[-8000:],
        "stderr": stderr_txt[-4000:],
        "figures": figures,
        "figure_count": len(figures),
        "script": str(p),
        "error": "Python exception during execution" if had_traceback else None,
    }


def tool_fs_render_csv(path: str, max_rows: int = 500) -> dict:
    """
    Render a CSV file as an HTML table for the preview pane.
    """
    try:
        max_rows = int(max_rows)
    except (TypeError, ValueError):
        max_rows = 500

    p = _resolve_within(path, READ_JAILS)
    if p is None or not p.is_file() or p.suffix.lower() != ".csv":
        return {"ok": False, "error": "not a CSV or not allowed"}

    import csv as _csv, html as _html
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        reader = _csv.reader(f)
        rows = []
        for i, row in enumerate(reader):
            if i > max_rows:
                break
            rows.append(row)

    if not rows:
        return {"ok": False, "error": "empty CSV"}

    header = rows[0]
    body = rows[1:]
    thead = "<tr>" + "".join(f"<th>{_html.escape(c)}</th>" for c in header) + "</tr>"
    trs = []
    for r in body:
        trs.append("<tr>" + "".join(f"<td>{_html.escape(c)}</td>" for c in r) + "</tr>")

    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
body {{ margin: 0; padding: 12px; font: 13px -apple-system, system-ui, sans-serif; background: #fafaf9; color: #1a1816; }}
table {{ border-collapse: collapse; width: 100%; font-size: 12px; }}
th, td {{ padding: 6px 10px; border-bottom: 1px solid #e5e3de; text-align: left; }}
th {{ background: #f0efeb; font-weight: 600; position: sticky; top: 0; }}
tr:hover td {{ background: #f5f4f0; }}
</style></head>
<body><table><thead>{thead}</thead><tbody>{''.join(trs)}</tbody></table></body></html>"""

    return {
        "ok": True,
        "path": str(p),
        "rows": len(body),
        "columns": len(header),
        "html": html_doc,
    }


def tool_fs_render_notebook(path: str) -> dict:
    """
    Render a Jupyter notebook as self-contained HTML for the preview pane.
    Includes cell sources and outputs (text, images, errors).
    """
    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    import html as _html
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        nb = json.load(f)

    cells = nb.get("cells", [])
    out = []
    for i, c in enumerate(cells):
        ctype = c.get("cell_type")
        src = "".join(c.get("source", []))
        if ctype == "markdown":
            out.append(f'<div class="cell md"><pre>{_html.escape(src)}</pre></div>')
        elif ctype == "code":
            out.append(f'<div class="cell code"><div class="cell-label">In [{i}]</div><pre>{_html.escape(src)}</pre>')
            for o in c.get("outputs", []) or []:
                ot = o.get("output_type")
                if ot == "stream":
                    t = "".join(o.get("text", []))
                    out.append(f'<pre class="out stream">{_html.escape(t)}</pre>')
                elif ot in ("execute_result", "display_data"):
                    data = o.get("data", {}) or {}
                    if "text/plain" in data:
                        t = "".join(data["text/plain"])
                        out.append(f'<pre class="out">{_html.escape(t)}</pre>')
                    if "image/png" in data:
                        b64 = "".join(data["image/png"]).replace("\n", "")
                        out.append(f'<img class="out-img" src="data:image/png;base64,{b64}"/>')
                elif ot == "error":
                    tb = "".join(o.get("traceback", []))
                    out.append(f'<pre class="out err">{_html.escape(tb)}</pre>')
            out.append("</div>")

    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
body {{ margin: 0; padding: 16px; font: 13px -apple-system, system-ui, sans-serif; background: #fafaf9; color: #1a1816; }}
.cell {{ margin-bottom: 14px; border: 1px solid #e5e3de; border-radius: 5px; overflow: hidden; }}
.cell-label {{ font-size: 10px; color: #7a756a; padding: 4px 8px; background: #f0efeb; font-family: monospace; }}
pre {{ margin: 0; padding: 10px 12px; font: 12px "SF Mono", Menlo, monospace; white-space: pre-wrap; word-break: break-word; }}
.cell.code pre {{ background: #fff; }}
.md pre {{ background: #f5f4f0; color: #4a4640; }}
.out {{ background: #f8f7f3; border-top: 1px solid #e5e3de; color: #333; }}
.out.err {{ color: #b8554e; }}
.out-img {{ max-width: 100%; display: block; padding: 8px; background: #fff; }}
</style></head>
<body>{''.join(out)}</body></html>"""

    return {"ok": True, "path": str(p), "cells": len(cells), "html": html_doc}


def tool_py_run_code(run_id: str, code: str, timeout_s=300) -> dict:
    """
    Run a Python code string directly and capture figures. Use this
    for quick scripts without needing to write a file first.
    """
    try:
        timeout_s = int(timeout_s)
    except (TypeError, ValueError):
        timeout_s = 300

    if not code or not code.strip():
        return {"ok": False, "error": "empty code"}

    run_dir = WRITE_JAIL / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    script_path = run_dir / "_inline_code.py"
    script_path.write_text(code)

    # Pass the ABSOLUTE path so _resolve_write finds it in the sandbox.
    return tool_py_run_and_capture(run_id, str(script_path), timeout_s)


def tool_nb_exec(path, timeout_s=1800, stop_on_error=True) -> dict:
    """
    Execute a Jupyter notebook cell-by-cell. Returns per-cell results.
    Runs in-process; captured stdout/stderr/figures are returned as JSON.
    """
    try:
        timeout_s = int(timeout_s)
    except (TypeError, ValueError):
        timeout_s = 1800

    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    import io as _io
    import contextlib as _ctx
    import base64 as _b64
    import time as _time

    with open(p, "r", encoding="utf-8", errors="replace") as f:
        nb = json.load(f)

    cells = nb.get("cells", [])
    ns = {"__name__": "__nb_exec__", "__file__": str(p)}
    results = []
    started = _time.time()

    # Force matplotlib to Agg backend and capture figures
    exec(
        "import matplotlib\n"
        "matplotlib.use('Agg')\n"
        "import matplotlib.pyplot as plt\n"
        "plt.show = lambda *a, **k: None\n",
        ns,
    )

    def _figures_b64():
        figs = []
        try:
            for num in ns["plt"].get_fignums():
                fig = ns["plt"].figure(num)
                buf = _io.BytesIO()
                fig.savefig(buf, format="png", bbox_inches="tight", dpi=110)
                buf.seek(0)
                figs.append(_b64.b64encode(buf.read()).decode("ascii"))
            ns["plt"].close("all")
        except Exception:
            pass
        return figs

    for i, cell in enumerate(cells):
        if _time.time() - started > timeout_s:
            results.append({"i": i, "ok": False, "error": "notebook timeout"})
            break
        if cell.get("cell_type") != "code":
            continue

        src_code = "".join(cell.get("source", []))
        stdout = _io.StringIO()
        stderr = _io.StringIO()
        cell_result = {"i": i, "ok": True, "stdout": "", "stderr": "", "error": None, "figures": []}

        try:
            with _ctx.redirect_stdout(stdout), _ctx.redirect_stderr(stderr):
                exec(compile(src_code, f"<nb cell {i}>", "exec"), ns)
            cell_result["figures"] = _figures_b64()
        except Exception as e:
            import traceback as _tb
            cell_result["ok"] = False
            cell_result["error"] = str(e)
            cell_result["stderr"] = _tb.format_exc()[-2000:]

        cell_result["stdout"] = stdout.getvalue()[-4000:]
        cell_result["stderr"] = (cell_result["stderr"] or stderr.getvalue())[-2000:]
        results.append(cell_result)

        if not cell_result["ok"] and stop_on_error:
            # Fill remaining cells as skipped
            for j in range(i + 1, len(cells)):
                if cells[j].get("cell_type") == "code":
                    results.append({"i": j, "ok": False, "error": "skipped after earlier failure"})
            break

    total_ok = sum(1 for r in results if r.get("ok"))
    return {
        "ok": all(r.get("ok") for r in results),
        "path": str(p),
        "cells_total": len(cells),
        "cells_run": len(results),
        "cells_ok": total_ok,
        "results": results,
    }


def tool_nb_run_papermill(path, output_path=None, params=None,
                          timeout_s=1800) -> dict:
    """
    Execute a notebook end-to-end with papermill. Returns the executed
    notebook path plus a summary of every cell's output.
    """
    import subprocess as _sp, tempfile as _tf, os as _os

    try:
        timeout_s = int(timeout_s)
    except (TypeError, ValueError):
        timeout_s = 1800

    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    # Output path
    if not output_path:
        output_path = str(Path("/tmp") / f"papermill_{uuid.uuid4().hex[:8]}.ipynb")
    else:
        op = _resolve_write(output_path, "papermill")
        if op is None:
            # fall back to a temp file
            output_path = str(Path("/tmp") / f"papermill_{uuid.uuid4().hex[:8]}.ipynb")
        else:
            output_path = str(op)

    cmd = [
        "papermill", str(p), output_path,
        "--kernel", "vllm",
        "--no-progress-bar",
    ]
    if params and isinstance(params, dict):
        for k, v in params.items():
            cmd.extend(["-p", str(k), str(v)])

    env = _os.environ.copy()
    try:
        proc = _sp.run(cmd, capture_output=True, text=True, timeout=timeout_s, env=env)
    except _sp.TimeoutExpired:
        return {"ok": False, "error": f"papermill timeout after {timeout_s}s",
                "output_path": output_path}

    # Parse the executed notebook
    try:
        import json as _j
        with open(output_path) as f:
            nb = _j.load(f)
    except Exception as e:
        return {"ok": False, "error": f"cannot read output notebook: {e}",
                "stdout": (proc.stdout or "")[-2000:],
                "stderr": (proc.stderr or "")[-2000:]}

    cells = []
    for i, c in enumerate(nb.get("cells", [])):
        if c.get("cell_type") != "code":
            continue
        text = ""
        err = None
        figs = 0
        for o in c.get("outputs", []) or []:
            ot = o.get("output_type")
            if ot == "stream":
                text += "".join(o.get("text", []))
            elif ot == "execute_result":
                data = o.get("data", {})
                if "text/plain" in data:
                    text += "".join(data["text/plain"])
                if "image/png" in data:
                    figs += 1
            elif ot == "display_data":
                if "image/png" in (o.get("data") or {}):
                    figs += 1
            elif ot == "error":
                err = {
                    "ename": o.get("ename"),
                    "evalue": o.get("evalue"),
                }
        cells.append({
            "i": i,
            "source_head": "".join(c.get("source", []))[:80],
            "text": text[-2000:],
            "error": err,
            "figures": figs,
        })

    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "output_path": output_path,
        "cells": cells,
        "cell_count": len(cells),
        "stdout": (proc.stdout or "")[-2000:],
        "stderr": (proc.stderr or "")[-2000:],
    }


def tool_nb_extract_values(output_path, patterns=None) -> dict:
    """
    Extract numeric values from a papermill-executed notebook.
    If patterns given, matches each; otherwise returns all numbers found.
    """
    p = _resolve_within(output_path, READ_JAILS) or Path(output_path)
    if not p.is_file():
        return {"ok": False, "error": f"file not found: {output_path}"}

    import json as _j, re as _re
    with open(p) as f:
        nb = _j.load(f)

    import re as _re2
    extracted = {}
    for i, c in enumerate(nb.get("cells", [])):
        if c.get("cell_type") != "code":
            continue
        for o in c.get("outputs", []) or []:
            text = ""
            if o.get("output_type") == "stream":
                text = "".join(o.get("text", []))
            elif o.get("output_type") in ("execute_result", "display_data"):
                data = o.get("data", {})
                if "text/plain" in data:
                    text = "".join(data["text/plain"])
            if not text:
                continue
            # Extract named values: "name: number" or "name = number"
            for m in _re2.finditer(r"([A-Za-z_][A-Za-z0-9_ ]*?)[:\s=]+([-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)",
                                    text, _re2.IGNORECASE):
                key = m.group(1).strip()
                try:
                    val = float(m.group(2))
                except ValueError:
                    continue
                key_clean = f"cell{i}__{key}".replace(" ", "_")
                if key_clean not in extracted:
                    extracted[key_clean] = val

    return {"ok": True, "values": extracted, "count": len(extracted)}


def tool_nb_diff(baseline_path, rerun_path) -> dict:
    """
    Compare two executed notebooks. Reports per-cell text differences.
    """
    p1 = _resolve_within(baseline_path, READ_JAILS) or Path(baseline_path)
    p2 = _resolve_within(rerun_path, READ_JAILS) or Path(rerun_path)

    if not p1.is_file() or not p2.is_file():
        return {"ok": False, "error": "one or both files not found"}

    import json as _j
    nb1 = _j.loads(p1.read_text())
    nb2 = _j.loads(p2.read_text())

    diffs = []
    cells1 = [c for c in nb1["cells"] if c.get("cell_type") == "code"]
    cells2 = [c for c in nb2["cells"] if c.get("cell_type") == "code"]

    for i, (c1, c2) in enumerate(zip(cells1, cells2)):
        t1 = ""
        t2 = ""
        for o in c1.get("outputs", []) or []:
            if o.get("output_type") == "stream":
                t1 += "".join(o.get("text", []))
            elif o.get("output_type") == "execute_result":
                t1 += "".join(o.get("data", {}).get("text/plain", []))
        for o in c2.get("outputs", []) or []:
            if o.get("output_type") == "stream":
                t2 += "".join(o.get("text", []))
            elif o.get("output_type") == "execute_result":
                t2 += "".join(o.get("data", {}).get("text/plain", []))
        if t1.strip() != t2.strip():
            diffs.append({
                "cell": i,
                "baseline": t1.strip()[:500],
                "rerun": t2.strip()[:500],
            })

    return {"ok": True, "diff_count": len(diffs), "diffs": diffs}


def tool_task_list(tasks_file) -> dict:
    """Read a task list JSON. Returns tasks with completion status."""
    p = Path(tasks_file)
    if not p.is_file():
        return {"ok": False, "error": f"tasks file not found: {tasks_file}"}
    try:
        import json as _j
        data = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid JSON: {e}"}

    tasks = data.get("tasks", [])
    done_ids = set(data.get("done", []))
    pending = [t for t in tasks if t.get("id") not in done_ids]
    next_task = pending[0] if pending else None

    return {
        "ok": True,
        "goal": data.get("goal", ""),
        "total": len(tasks),
        "done": len(done_ids),
        "pending": len(pending),
        "next_task": next_task,
        "all_done": len(pending) == 0,
    }


def tool_task_mark_done(tasks_file, task_id) -> dict:
    """Mark a task as complete in the tasks file."""
    p = Path(tasks_file)
    if not p.is_file():
        return {"ok": False, "error": f"tasks file not found: {tasks_file}"}

    try:
        import json as _j
        data = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid JSON: {e}"}

    done = set(data.get("done", []))
    tasks = data.get("tasks", [])
    valid_ids = {t.get("id") for t in tasks}
    if task_id not in valid_ids:
        return {"ok": False, "error": f"unknown task_id {task_id!r}",
                "valid_ids": sorted(valid_ids)}

    done.add(task_id)
    data["done"] = sorted(done)
    p.write_text(_j.dumps(data, indent=2))

    pending = [t for t in tasks if t.get("id") not in done]
    return {
        "ok": True,
        "task_id": task_id,
        "remaining": len(pending),
        "next_task": pending[0] if pending else None,
        "all_done": len(pending) == 0,
    }


def tool_nb_write_cell(path, index, source) -> dict:
    """Replace the source of a cell in a notebook (by index)."""
    try:
        index = int(index)
    except (TypeError, ValueError):
        return {"ok": False, "error": "index must be an integer"}

    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    # Writing .ipynb needs write access. Try write jail first.
    wp = _resolve_write(str(p), "nb_edit")
    if wp is None:
        return {"ok": False, "error": "notebook not writable at this path"}

    try:
        import json as _j
        nb = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid notebook: {e}"}

    cells = nb.get("cells", [])
    if index < 0 or index >= len(cells):
        return {"ok": False, "error": f"index {index} out of range (0..{len(cells)-1})"}

    # Normalize source into lines with trailing newlines
    lines = source.splitlines(keepends=True) if source else []
    if lines and not lines[-1].endswith("\n"):
        lines[-1] = lines[-1] + "\n"

    cells[index]["source"] = lines
    # Clear outputs since the code changed
    cells[index]["outputs"] = []
    cells[index]["execution_count"] = None

    wp.write_text(_j.dumps(nb, indent=1))
    return {"ok": True, "path": str(wp), "index": index, "lines": len(lines)}


def tool_nb_append_cell(path, source, cell_type="code") -> dict:
    """Append a new cell to a notebook."""
    if cell_type not in ("code", "markdown"):
        return {"ok": False, "error": "cell_type must be 'code' or 'markdown'"}

    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    wp = _resolve_write(str(p), "nb_edit")
    if wp is None:
        return {"ok": False, "error": "notebook not writable at this path"}

    try:
        import json as _j
        nb = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid notebook: {e}"}

    lines = source.splitlines(keepends=True) if source else []
    if lines and not lines[-1].endswith("\n"):
        lines[-1] = lines[-1] + "\n"

    new_cell = {
        "cell_type": cell_type,
        "metadata": {},
        "source": lines,
    }
    if cell_type == "code":
        new_cell["outputs"] = []
        new_cell["execution_count"] = None

    nb.setdefault("cells", []).append(new_cell)
    wp.write_text(_j.dumps(nb, indent=1))
    return {
        "ok": True,
        "path": str(wp),
        "index": len(nb["cells"]) - 1,
        "cell_type": cell_type,
    }


def tool_nb_insert_cell(path, index, source, cell_type="code") -> dict:
    """Insert a new cell at a specific index."""
    try:
        index = int(index)
    except (TypeError, ValueError):
        return {"ok": False, "error": "index must be an integer"}
    if cell_type not in ("code", "markdown"):
        return {"ok": False, "error": "cell_type must be 'code' or 'markdown'"}

    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    wp = _resolve_write(str(p), "nb_edit")
    if wp is None:
        return {"ok": False, "error": "notebook not writable at this path"}

    try:
        import json as _j
        nb = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid notebook: {e}"}

    cells = nb.setdefault("cells", [])
    if index < 0 or index > len(cells):
        return {"ok": False, "error": f"index {index} out of range (0..{len(cells)})"}

    lines = source.splitlines(keepends=True) if source else []
    if lines and not lines[-1].endswith("\n"):
        lines[-1] = lines[-1] + "\n"

    new_cell = {
        "cell_type": cell_type,
        "metadata": {},
        "source": lines,
    }
    if cell_type == "code":
        new_cell["outputs"] = []
        new_cell["execution_count"] = None

    cells.insert(index, new_cell)
    wp.write_text(_j.dumps(nb, indent=1))
    return {"ok": True, "path": str(wp), "index": index, "cell_type": cell_type}


def tool_nb_delete_cell(path, index) -> dict:
    """Delete a cell from a notebook."""
    try:
        index = int(index)
    except (TypeError, ValueError):
        return {"ok": False, "error": "index must be an integer"}

    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    wp = _resolve_write(str(p), "nb_edit")
    if wp is None:
        return {"ok": False, "error": "notebook not writable at this path"}

    try:
        import json as _j
        nb = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid notebook: {e}"}

    cells = nb.get("cells", [])
    if index < 0 or index >= len(cells):
        return {"ok": False, "error": f"index {index} out of range"}

    cells.pop(index)
    wp.write_text(_j.dumps(nb, indent=1))
    return {"ok": True, "path": str(wp), "cells_now": len(cells)}


def tool_nb_summary(path) -> dict:
    """Lightweight notebook cell list — index, type, source head, output count."""
    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}
    try:
        import json as _j
        nb = _j.loads(p.read_text())
    except Exception as e:
        return {"ok": False, "error": f"invalid notebook: {e}"}

    out = []
    for i, c in enumerate(nb.get("cells", [])):
        src = "".join(c.get("source", []))
        outs = c.get("outputs", []) or []
        has_err = any(o.get("output_type") == "error" for o in outs)
        out.append({
            "i": i,
            "type": c.get("cell_type"),
            "head": src[:100],
            "chars": len(src),
            "outputs": len(outs),
            "error": has_err,
        })
    return {"ok": True, "path": str(p), "cells": out, "count": len(out)}


def tool_nb_job_start(path, params=None, output_path=None,
                     start_at_cell=None) -> dict:
    """Spawn papermill in the background. Returns immediately with a job_id."""
    p = _resolve_within(path, READ_JAILS)
    if p is None or p.suffix.lower() != ".ipynb":
        return {"ok": False, "error": "not a notebook or not allowed"}

    job_id = uuid.uuid4().hex[:12]
    if not output_path:
        output_path = f"/tmp/nb_job_{job_id}.ipynb"
    log_path = f"/tmp/nb_job_{job_id}.log"

    cmd = ["papermill", str(p), str(output_path),
           "--kernel", "vllm", "--no-progress-bar",
           "--log-level", "INFO"]
    if start_at_cell is not None:
        try:
            cmd.extend(["--start-at-cell", str(int(start_at_cell))])
        except (TypeError, ValueError):
            pass
    if isinstance(params, dict):
        for k, v in params.items():
            cmd.extend(["-p", str(k), str(v)])

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    try:
        log_f = open(log_path, "w", buffering=1)
        proc = subprocess.Popen(
            cmd, stdout=log_f, stderr=subprocess.STDOUT,
            start_new_session=True, env=env, cwd=str(p.parent),
        )
    except Exception as e:
        return {"ok": False, "error": f"spawn failed: {e}"}

    conn = get_db()
    conn.execute(
        "INSERT INTO jobs (job_id, notebook_path, output_path, params_json, "
        "status, pid, started_at, updated_at, last_cell, error) "
        "VALUES (?, ?, ?, ?, 'running', ?, ?, ?, 0, NULL)",
        (job_id, str(p), str(output_path),
         json.dumps(params or {}), proc.pid, now(), now()),
    )
    conn.commit()
    conn.close()

    return {
        "ok": True, "job_id": job_id, "pid": proc.pid,
        "output_path": str(output_path), "log_path": log_path,
    }


def tool_nb_job_status(job_id) -> dict:
    """Check a background job's state."""
    conn = get_db()
    row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if not row:
        conn.close()
        return {"ok": False, "error": f"unknown job_id {job_id!r}"}

    pid = row["pid"]
    status = row["status"]
    output_path = row["output_path"] or ""
    log_path = f"/tmp/nb_job_{job_id}.log"

    alive = False
    if pid:
        try:
            os.kill(int(pid), 0)
            alive = True
        except (ProcessLookupError, PermissionError, TypeError):
            alive = False

    cells_done = 0
    log_tail = ""
    if os.path.exists(log_path):
        try:
            with open(log_path) as f:
                lines = f.readlines()
            if lines:
                log_tail = lines[-1].rstrip()
        except Exception:
            pass

    # Progress from the output notebook if it exists
    if output_path and os.path.exists(output_path):
        try:
            import json as _j
            nb = _j.loads(Path(output_path).read_text())
            exec_count = 0
            total_code = 0
            for c in nb.get("cells", []):
                if c.get("cell_type") != "code":
                    continue
                total_code += 1
                if c.get("execution_count") is not None:
                    exec_count += 1
            cells_done = exec_count
        except Exception:
            pass

    if status == "running" and not alive:
        new_status = "failed"
        err_msg = None
        if output_path and os.path.exists(output_path):
            try:
                import json as _j
                nb = _j.loads(Path(output_path).read_text())
                has_err = False
                exec_count = 0
                for c in nb.get("cells", []):
                    if c.get("cell_type") != "code":
                        continue
                    if c.get("execution_count") is not None:
                        exec_count += 1
                    for o in c.get("outputs", []) or []:
                        if o.get("output_type") == "error":
                            has_err = True
                            if not err_msg:
                                err_msg = f"{o.get('ename')}: {o.get('evalue')}"
                new_status = "failed" if has_err else "done"
                cells_done = exec_count
            except Exception as e:
                new_status = "failed"
                err_msg = f"output notebook unreadable: {e}"
        conn.execute(
            "UPDATE jobs SET status = ?, updated_at = ?, last_cell = ?, error = ? "
            "WHERE job_id = ?",
            (new_status, now(), cells_done, err_msg, job_id),
        )
        conn.commit()
        status = new_status
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()

    out = dict(row)
    out["alive"] = alive
    out["cells_done"] = cells_done
    out["log_tail"] = log_tail[-300:]
    conn.close()
    return out


def tool_nb_job_stop(job_id) -> dict:
    """Send SIGTERM (then SIGKILL) to a running job."""
    conn = get_db()
    row = conn.execute("SELECT pid, status FROM jobs WHERE job_id = ?",
                       (job_id,)).fetchone()
    if not row:
        conn.close()
        return {"ok": False, "error": f"unknown job_id {job_id!r}"}

    pid = row["pid"]
    if pid and row["status"] == "running":
        try:
            pgid = os.getpgid(int(pid))
            os.killpg(pgid, 15)
            time.sleep(2)
            try:
                os.killpg(pgid, 0)
                os.killpg(pgid, 9)
            except ProcessLookupError:
                pass
        except (ProcessLookupError, PermissionError):
            pass

        conn.execute(
            "UPDATE jobs SET status = 'stopped', updated_at = ? WHERE job_id = ?",
            (now(), job_id),
        )
        conn.commit()

    conn.close()
    return {"ok": True, "job_id": job_id, "status": "stopped"}


def tool_nb_job_list(limit=20) -> dict:
    """List recent jobs. Reaps zombie 'running' entries whose process is dead."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 20

    conn = get_db()

    # Reap: any row marked running whose pid is no longer alive
    running = conn.execute(
        "SELECT job_id, pid, output_path FROM jobs WHERE status = 'running'"
    ).fetchall()
    for r in running:
        pid = r["pid"]
        alive = False
        if pid:
            try:
                os.kill(int(pid), 0)
                alive = True
            except (ProcessLookupError, PermissionError, TypeError, ValueError):
                alive = False
        if not alive:
            # Was the output notebook finished? Try to determine final state
            final_status = "failed"
            err_msg = None
            op = r["output_path"]
            if op and os.path.exists(op):
                try:
                    import json as _j
                    nb = _j.loads(Path(op).read_text())
                    has_err = False
                    for c in nb.get("cells", []):
                        for o in c.get("outputs", []) or []:
                            if o.get("output_type") == "error":
                                has_err = True
                                break
                    final_status = "failed" if has_err else "done"
                except Exception:
                    pass
            conn.execute(
                "UPDATE jobs SET status = ?, updated_at = ?, error = COALESCE(error, ?) "
                "WHERE job_id = ?",
                (final_status, now(), err_msg, r["job_id"]),
            )
    conn.commit()

    rows = conn.execute(
        "SELECT job_id, notebook_path, status, started_at, updated_at, "
        "last_cell, error FROM jobs ORDER BY started_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return {"ok": True, "jobs": [dict(r) for r in rows], "count": len(rows)}


def tool_resource_add_pdf(path, doc_id=None) -> dict:
    """
    Extract text from a PDF and add it to the resource index.
    Saves <doc_id>.txt under RESOURCES_RAW_DIR.
    """
    p = _resolve_within(path, READ_JAILS)
    if p is None or not p.is_file():
        return {"ok": False, "error": "PDF not found or not allowed"}
    if p.suffix.lower() != ".pdf":
        return {"ok": False, "error": "not a PDF"}

    try:
        from pypdf import PdfReader
    except ImportError:
        return {"ok": False, "error": "pypdf not installed"}

    try:
        reader = PdfReader(str(p))
        pages = []
        for i, page in enumerate(reader.pages):
            try:
                txt = page.extract_text() or ""
            except Exception:
                txt = ""
            if txt.strip():
                pages.append(f"\n\n=== Page {i+1} ===\n\n" + txt)
        full_text = "".join(pages)
    except Exception as e:
        return {"ok": False, "error": f"PDF read failed: {e}"}

    if not full_text.strip():
        return {"ok": False, "error": "PDF produced no extractable text (scanned image?)"}

    RESOURCES_RAW_DIR.mkdir(parents=True, exist_ok=True)
    stem = doc_id or p.stem.replace(" ", "_")[:80]
    out_path = RESOURCES_RAW_DIR / f"{stem}.txt"
    out_path.write_text(full_text)

    return {
        "ok": True,
        "doc_id": stem,
        "text_path": str(out_path),
        "chars": len(full_text),
        "pages": len(reader.pages),
        "source_pdf": str(p),
    }


def tool_resource_fetch_arxiv(query, max_results=3) -> dict:
    """
    Search arXiv for a query, download the PDFs, extract text,
    and add each to the resource index.
    """
    import urllib.request as _ur, urllib.parse as _up
    import xml.etree.ElementTree as _ET
    import tempfile as _tf

    try:
        max_results = int(max_results)
    except (TypeError, ValueError):
        max_results = 3
    max_results = max(1, min(max_results, 10))

    # 1. Query arXiv API via requests (handles headers + encoding properly)
    import requests as _rq

    params = {
        "search_query": f'all:"{query}"',
        "start": 0,
        "max_results": max_results,
        "sortBy": "relevance",
        "sortOrder": "descending",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    if _PROXY_COOKIE:
        headers["Cookie"] = _PROXY_COOKIE
    try:
        resp = _rq.get("https://export.arxiv.org/api/query",
                       params=params, headers=headers, timeout=30,
                       verify=not _INSECURE_SSL,
                       proxies=_rq_proxies())
        resp.raise_for_status()
        xml_bytes = resp.content
    except Exception as e:
        return {"ok": False, "error": f"arXiv query failed: {e}",
                "params": params}

    # 2. Parse Atom feed
    try:
        root = _ET.fromstring(xml_bytes)
    except Exception as e:
        return {"ok": False, "error": f"arXiv XML parse failed: {e}"}

    ns = {"a": "http://www.w3.org/2005/Atom"}
    entries = root.findall("a:entry", ns)
    if not entries:
        return {"ok": True, "added": [], "count": 0,
                "note": "arXiv returned zero results"}

    # 3. For each entry, find the PDF link and download it
    added = []
    for entry in entries:
        title_el = entry.find("a:title", ns)
        title = (title_el.text or "").strip() if title_el is not None else "untitled"
        pdf_url = None
        for link in entry.findall("a:link", ns):
            if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                pdf_url = link.attrib.get("href")
                break
        if not pdf_url:
            continue

        try:
            pdf_resp = _rq.get(pdf_url, headers=headers, timeout=60,
                                verify=not _INSECURE_SSL,
                                proxies=_rq_proxies())
            pdf_resp.raise_for_status()
            pdf_bytes = pdf_resp.content
        except Exception as e:
            added.append({"title": title, "ok": False, "error": f"download failed: {e}"})
            continue

        # Save to temp then extract text inline (bypass jail — this is a temp file we own)
        with _tf.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(pdf_bytes)
            tmp_path = tf.name

        stem = "".join(c if c.isalnum() or c in "._-" else "_" for c in title)[:80]
        doc_id = f"arxiv_{stem}"

        try:
            from pypdf import PdfReader as _PR
            reader = _PR(tmp_path)
            pages = []
            for i, page in enumerate(reader.pages):
                try:
                    t = page.extract_text() or ""
                except Exception:
                    t = ""
                if t.strip():
                    pages.append(f"\n\n=== Page {i+1} ===\n\n" + t)
            full_text = "".join(pages)

            if not full_text.strip():
                added.append({"title": title, "ok": False,
                              "error": "no extractable text (scanned?)"})
            else:
                RESOURCES_RAW_DIR.mkdir(parents=True, exist_ok=True)
                out_path = RESOURCES_RAW_DIR / f"{doc_id}.txt"
                out_path.write_text(full_text)
                added.append({
                    "ok": True,
                    "doc_id": doc_id,
                    "title": title,
                    "arxiv_url": pdf_url,
                    "text_path": str(out_path),
                    "chars": len(full_text),
                    "pages": len(reader.pages),
                })
        except Exception as e:
            added.append({"title": title, "ok": False, "error": f"extract failed: {e}"})
        finally:
            try:
                Path(tmp_path).unlink()
            except Exception:
                pass

    return {
        "ok": True,
        "query": query,
        "added": added,
        "count": len([a for a in added if a.get("ok")]),
    }


def tool_html_test(path_or_url, wait_ms=1500) -> dict:
    """
    Load an HTML file (or URL) in headless Chromium.
    Reports console errors and page errors, saves a screenshot.
    """
    import asyncio as _aio

    if not path_or_url:
        return {"ok": False, "error": "path or URL required"}

    try:
        wait_ms = int(wait_ms)
    except (TypeError, ValueError):
        wait_ms = 1500

    # Resolve local file paths. html.test is read-only and doesn't leak
    # file contents back to the model, so we accept any existing file.
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        target = path_or_url
    else:
        p = Path(path_or_url).expanduser()
        if not p.is_file():
            return {"ok": False, "error": f"file not found: {path_or_url}"}
        target = p.resolve().as_uri()

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return {"ok": False, "error": "playwright not installed. Run: playwright install chromium"}

    async def _run():
        console = []
        errors = []
        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(headless=True)
            except Exception as e:
                return {"ok": False, "error": f"chromium launch failed: {e}. Run: playwright install chromium"}
            _kw = {"viewport": {"width": 1000, "height": 700}}
            if _INSECURE_SSL:
                _kw["ignore_https_errors"] = True
            if _PROXY_COOKIE:
                _kw["extra_http_headers"] = {"Cookie": _PROXY_COOKIE}
            ctx = await browser.new_context(**_kw)
            page = await ctx.new_page()
            page.on("console", lambda msg: console.append({"type": msg.type, "text": msg.text}))
            page.on("pageerror", lambda err: errors.append(str(err)))
            try:
                await page.goto(target, wait_until="load", timeout=15000)
            except Exception as e:
                await browser.close()
                return {"ok": False, "error": f"navigation failed: {e}"}
            await page.wait_for_timeout(wait_ms)
            shot_path = f"/tmp/html_test_{uuid.uuid4().hex[:8]}.png"
            try:
                await page.screenshot(path=shot_path, full_page=False)
            except Exception:
                shot_path = None
            title = await page.title()
            # Sample of visible text
            try:
                body_text = (await page.inner_text("body"))[:500]
            except Exception:
                body_text = ""
            await browser.close()
            return {
                "ok": True,
                "target": target,
                "title": title,
                "body_text": body_text,
                "console": console[-20:],
                "errors": errors,
                "screenshot": shot_path,
                "console_error_count": sum(1 for c in console if c["type"] == "error"),
            }

    try:
        return _aio.run(_run())
    except RuntimeError:
        # Running inside an existing event loop — use a nested loop
        loop = _aio.new_event_loop()
        try:
            return loop.run_until_complete(_run())
        finally:
            loop.close()


def tool_web_search(query, k=5) -> dict:
    """Search via DuckDuckGo lite (works through SOCKS). Fallbacks: html, ddgs, bing."""
    import requests as _rq
    from bs4 import BeautifulSoup as _BS
    import time as _time

    try:
        k = int(k)
    except (TypeError, ValueError):
        k = 5
    k = max(1, min(k, 15))

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if _PROXY_COOKIE:
        headers["Cookie"] = _PROXY_COOKIE

    errors = []
    results = []

    # ── Engine 1: DDG lite (most reliable through SOCKS) ──
    try:
        resp = _rq.post(
            "https://lite.duckduckgo.com/lite/",
            data={"q": query},
            headers=headers, timeout=25,
            verify=not _INSECURE_SSL,
            proxies=_rq_proxies(),
        )
        if resp.status_code == 200:
            soup = _BS(resp.text, "html.parser")
            # lite uses a table; results are <tr> with a.result-link inside
            for a in soup.select("a.result-link"):
                if len(results) >= k:
                    break
                href = a.get("href", "")
                if not href.startswith(("http://", "https://")):
                    continue
                title = a.get_text(strip=True)
                # Snippet is usually in the next <td class="result-snippet">
                snippet = ""
                tr = a.find_parent("tr")
                if tr:
                    snip_td = tr.select_one("td.result-snippet")
                    if snip_td:
                        snippet = snip_td.get_text(strip=True)[:300]
                results.append({
                    "title": title,
                    "url": href,
                    "snippet": snippet,
                })
            if not results:
                # Fallback: look for any http link inside table rows
                for tr in soup.select("tr"):
                    if len(results) >= k:
                        break
                    a = tr.select_one("a[href^='http']")
                    if not a:
                        continue
                    results.append({
                        "title": a.get_text(strip=True),
                        "url": a.get("href", ""),
                        "snippet": "",
                    })
            if not results:
                errors.append(f"ddg-lite: 0 parsed results from {len(resp.text)} chars")
        else:
            errors.append(f"ddg-lite: HTTP {resp.status_code}")
    except Exception as e:
        errors.append(f"ddg-lite: {str(e)[:120]}")

    # ── Engine 2: ddgs package ──
    if not results:
        try:
            from ddgs import DDGS
            _kw = {}
            if _SOCKS:
                _kw["proxy"] = _SOCKS
            with DDGS(**_kw) as ddgs:
                raw = list(ddgs.text(query, max_results=k))
            for r in raw:
                results.append({
                    "title": r.get("title", ""),
                    "url": r.get("href", "") or r.get("url", ""),
                    "snippet": (r.get("body", "") or "")[:300],
                })
            if not results:
                errors.append("ddgs: 0 results")
        except Exception as e:
            errors.append(f"ddgs: {str(e)[:120]}")

    # ── Engine 3: Bing (junk-prone, last resort) ──
    if not results:
        try:
            resp = _rq.get(
                "https://www.bing.com/search",
                params={"q": query},
                headers=headers, timeout=25,
                verify=not _INSECURE_SSL,
                proxies=_rq_proxies(),
            )
            if resp.status_code == 200:
                soup = _BS(resp.text, "html.parser")
                for li in soup.select("li.b_algo"):
                    if len(results) >= k:
                        break
                    a = li.select_one("h2 a")
                    if not a:
                        continue
                    results.append({
                        "title": a.get_text(strip=True),
                        "url": a.get("href", ""),
                        "snippet": (li.select_one(".b_caption p") or li.select_one("p") or {}).get_text(strip=True)[:300] if (li.select_one(".b_caption p") or li.select_one("p")) else "",
                    })
            if not results:
                errors.append("bing: 0 results")
        except Exception as e:
            errors.append(f"bing: {str(e)[:120]}")

    if not results:
        return {"ok": True, "query": query, "results": [],
                "count": 0, "note": "no results — " + "; ".join(errors)}

    # Dedupe by URL
    seen = set()
    deduped = []
    for r in results:
        if r["url"] in seen:
            continue
        seen.add(r["url"])
        deduped.append(r)

    return {"ok": True, "query": query,
            "results": deduped[:k], "count": len(deduped[:k])}




def tool_web_fetch(url, max_chars=8000) -> dict:
    """Fetch a URL and return clean text (HTML stripped)."""
    import requests as _rq
    from bs4 import BeautifulSoup as _BS

    try:
        max_chars = int(max_chars)
    except (TypeError, ValueError):
        max_chars = 8000

    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "url must start with http:// or https://"}

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    if _PROXY_COOKIE:
        headers["Cookie"] = _PROXY_COOKIE
    try:
        resp = _rq.get(url, headers=headers, timeout=30, allow_redirects=True,
                        verify=not _INSECURE_SSL,
                        proxies=_rq_proxies())
        resp.raise_for_status()
    except Exception as e:
        return {"ok": False, "error": f"fetch failed: {e}"}

    ctype = resp.headers.get("Content-Type", "").lower()
    if "pdf" in ctype:
        return {"ok": False, "error": "URL points to a PDF — use web.read_pdf",
                "content_type": ctype}
    # JSON APIs — return raw body (no HTML parsing)
    if "json" in ctype:
        text = resp.text
        return {
            "ok": True,
            "url": url,
            "content_type": ctype,
            "format": "json",
            "text": text[:max_chars],
            "truncated": len(text) > max_chars,
            "chars_total": len(text),
        }
    if "html" not in ctype and "text" not in ctype:
        return {"ok": False, "error": f"unsupported content-type: {ctype}"}

    soup = _BS(resp.text, "html.parser")
    # Drop scripts/styles/nav/footer
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    # Collapse blank lines
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    text = "\n".join(lines)

    title = soup.title.get_text(strip=True) if soup.title else ""
    return {
        "ok": True,
        "url": url,
        "title": title,
        "text": text[:max_chars],
        "truncated": len(text) > max_chars,
        "chars_total": len(text),
    }


def tool_web_read_pdf(url, doc_id=None) -> dict:
    """Fetch a PDF from a URL and add its extracted text to the resource index."""
    import requests as _rq, tempfile as _tf
    from pypdf import PdfReader as _PR

    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "url must start with http:// or https://"}

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    if _PROXY_COOKIE:
        headers["Cookie"] = _PROXY_COOKIE
    try:
        resp = _rq.get(url, headers=headers, timeout=90,
                        verify=not _INSECURE_SSL,
                        proxies=_rq_proxies())
        resp.raise_for_status()
        pdf_bytes = resp.content
    except Exception as e:
        return {"ok": False, "error": f"download failed: {e}"}

    with _tf.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(pdf_bytes)
        tmp_path = tf.name

    try:
        reader = _PR(tmp_path)
        pages = []
        for i, page in enumerate(reader.pages):
            try:
                t = page.extract_text() or ""
            except Exception:
                t = ""
            if t.strip():
                pages.append(f"\n\n=== Page {i+1} ===\n\n" + t)
        full_text = "".join(pages)
        if not full_text.strip():
            return {"ok": False, "error": "no extractable text (scanned image?)"}

        import re as _re
        if not doc_id:
            stem = url.rstrip("/").split("/")[-1]
            stem = _re.sub(r"\.pdf$", "", stem, flags=_re.I)
            stem = _re.sub(r"[^A-Za-z0-9_.-]", "_", stem)[:80]
            doc_id = f"web_{stem}"

        RESOURCES_RAW_DIR.mkdir(parents=True, exist_ok=True)
        out_path = RESOURCES_RAW_DIR / f"{doc_id}.txt"
        out_path.write_text(full_text)
        return {
            "ok": True,
            "doc_id": doc_id,
            "url": url,
            "text_path": str(out_path),
            "chars": len(full_text),
            "pages": len(reader.pages),
        }
    finally:
        try:
            Path(tmp_path).unlink()
        except Exception:
            pass


def tool_memory_remember(key, value) -> dict:
    """Store or update a memory. Keys are short slugs like 'user_name'."""
    key = str(key).strip()[:120]
    value = str(value).strip()[:4000]
    if not key or not value:
        return {"ok": False, "error": "key and value required"}
    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM memories WHERE key = ?", (key,)
    ).fetchone()
    ts = now()
    if existing:
        conn.execute(
            "UPDATE memories SET value = ?, updated_at = ? WHERE key = ?",
            (value, ts, key),
        )
        action = "updated"
    else:
        conn.execute(
            "INSERT INTO memories (key, value, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (key, value, ts, ts),
        )
        action = "created"
    conn.commit()
    conn.close()
    return {"ok": True, "key": key, "action": action}


def tool_memory_recall(query) -> dict:
    """Search memories by key or value substring (case-insensitive)."""
    query = str(query).strip().lower()
    if not query:
        return {"ok": False, "error": "query required"}
    conn = get_db()
    rows = conn.execute(
        "SELECT key, value, updated_at FROM memories "
        "WHERE LOWER(key) LIKE ? OR LOWER(value) LIKE ? "
        "ORDER BY updated_at DESC LIMIT 20",
        (f"%{query}%", f"%{query}%"),
    ).fetchall()
    conn.close()
    return {"ok": True, "query": query,
            "hits": [dict(r) for r in rows], "count": len(rows)}


def tool_memory_list() -> dict:
    """List all stored memories (newest first)."""
    conn = get_db()
    rows = conn.execute(
        "SELECT key, value, updated_at FROM memories "
        "ORDER BY updated_at DESC LIMIT 100"
    ).fetchall()
    conn.close()
    return {"ok": True, "memories": [dict(r) for r in rows],
            "count": len(rows)}


def _memory_context(max_chars=1500) -> str:
    """Compact memory dump for system prompt injection."""
    try:
        conn = get_db()
        rows = conn.execute(
            "SELECT key, value FROM memories ORDER BY updated_at DESC LIMIT 30"
        ).fetchall()
        conn.close()
    except Exception:
        return ""
    if not rows:
        return ""
    parts = ["KNOWN FACTS ABOUT THE USER (from prior sessions):"]
    used = 0
    for r in rows:
        line = f"- {r['key']}: {r['value']}"
        if used + len(line) > max_chars:
            break
        parts.append(line)
        used += len(line)
    return "\n".join(parts)


# ── Memory engine ────────────────────────────────────────
#
# Three layers, auto-written, auto-retrieved. Non-blocking writes.

import re as _re_mem
from collections import Counter as _Counter_mem

_STOPWORDS = {
    "the","a","an","and","or","but","if","then","so","of","to","in","on",
    "at","for","with","by","from","up","about","into","over","after",
    "is","are","was","were","be","been","being","have","has","had","do",
    "does","did","will","would","should","could","can","may","might","must",
    "i","you","he","she","it","we","they","me","him","her","us","them",
    "my","your","his","its","our","their","this","that","these","those",
    "what","which","who","when","where","why","how","here","there","now",
    "then","than","as","also","just","only","very","much","more","most",
    "some","any","all","no","not","yes","ok","okay","well","like","get",
    "got","go","going","gone","make","made","take","took","give","gave",
    "say","said","use","used","using","want","wanted","need","needed",
    "know","knew","see","saw","think","thought","come","came","look",
}


def _extract_keywords(text: str, top_k: int = 20) -> list[str]:
    """Lowercase, filter stopwords, return top_k most frequent tokens >= 3 chars."""
    if not text:
        return []
    words = _re_mem.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", text.lower())
    filtered = [w for w in words if w not in _STOPWORDS and len(w) >= 3]
    return [w for w, _ in _Counter_mem(filtered).most_common(top_k)]


def _summarize_segment(messages: list) -> str:
    """Ask vLLM for a 3-sentence summary of a conversation segment."""
    try:
        import requests as _rq
        transcript = "\n".join(
            f"{m.get('role','?')}: {str(m.get('content',''))[:600]}"
            for m in messages if isinstance(m, dict)
        )[:6000]
        if not transcript.strip():
            return ""
        prompt = (
            "Summarize this conversation segment in 3 short sentences. "
            "Focus on: topic, decisions made, facts discovered, code artifacts produced. "
            "No preamble. Just the summary.\n\n"
            f"---\n{transcript}\n---"
        )
        r = _rq.post(
            VLLM_URL,
            json={
                "model": MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "max_tokens": 180,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=45,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"[mem] summarize failed: {e}", file=__import__("sys").stderr)
        return ""


def _extract_facts(messages: list) -> list:
    """Ask vLLM to extract durable facts from a segment as JSON."""
    try:
        import requests as _rq, json as _j
        transcript = "\n".join(
            f"{m.get('role','?')}: {str(m.get('content',''))[:600]}"
            for m in messages if isinstance(m, dict)
        )[:6000]
        if not transcript.strip():
            return []
        prompt = (
            "Extract durable facts about the user or their project from this "
            "exchange. Only include facts the user stated or confirmed — not "
            "transient questions, not model speculation. Return a JSON array "
            "of {\"key\": \"snake_case_slug\", \"value\": \"fact\"}. "
            "If there are no durable facts, return []. No prose, just JSON.\n\n"
            f"---\n{transcript}\n---"
        )
        r = _rq.post(
            VLLM_URL,
            json={
                "model": MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 300,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=45,
        )
        r.raise_for_status()
        raw = r.json()["choices"][0]["message"]["content"].strip()
        # Strip markdown fences if present
        raw = _re_mem.sub(r"^```(?:json)?\s*", "", raw)
        raw = _re_mem.sub(r"\s*```$", "", raw)
        # Find the first [...] block
        m = _re_mem.search(r"\[.*\]", raw, _re_mem.DOTALL)
        if not m:
            return []
        data = _j.loads(m.group(0))
        if not isinstance(data, list):
            return []
        return [f for f in data if isinstance(f, dict) and f.get("key") and f.get("value")]
    except Exception as e:
        print(f"[mem] extract_facts failed: {e}", file=__import__("sys").stderr)
        return []


def _store_summary(conversation_id: int, turn_start: int, turn_end: int,
                   summary: str, keywords: list) -> None:
    try:
        conn = get_db()
        conn.execute(
            "INSERT INTO conversation_summaries "
            "(conversation_id, turn_start, turn_end, summary, keywords, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (conversation_id, turn_start, turn_end, summary,
             ",".join(keywords), now()),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[mem] store_summary failed: {e}", file=__import__("sys").stderr)


def _store_fact(key: str, value: str) -> None:
    try:
        conn = get_db()
        existing = conn.execute("SELECT id FROM memories WHERE key = ?", (key,)).fetchone()
        ts = now()
        if existing:
            conn.execute(
                "UPDATE memories SET value = ?, updated_at = ? WHERE key = ?",
                (value, ts, key),
            )
        else:
            conn.execute(
                "INSERT INTO memories (key, value, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (key, value, ts, ts),
            )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[mem] store_fact failed: {e}", file=__import__("sys").stderr)


def _retrieve_relevant_summaries(query: str, k: int = 3) -> list:
    """Score summaries against query keywords with IDF weighting."""
    qk = set(_extract_keywords(query))
    if not qk:
        return []
    try:
        conn = get_db()
        rows = conn.execute(
            "SELECT id, conversation_id, summary, keywords, turn_start, turn_end, created_at "
            "FROM conversation_summaries ORDER BY created_at DESC LIMIT 500"
        ).fetchall()
        conn.close()
    except Exception:
        return []
    if not rows:
        return []

    # IDF: how many summaries contain each keyword
    doc_freq = _Counter_mem()
    for r in rows:
        for w in set(r["keywords"].split(",")):
            doc_freq[w] += 1
    total = len(rows)

    scored = []
    for r in rows:
        kw = set(r["keywords"].split(","))
        score = 0.0
        for w in qk & kw:
            score += 1.0 + (total / (1 + doc_freq.get(w, 0)))
        if score > 0:
            scored.append((score, dict(r)))
    scored.sort(key=lambda x: -x[0])
    return [s[1] for s in scored[:k]]


def _memory_context(query: str = "", max_chars: int = 2500) -> str:
    """
    Build the layered memory block for the system prompt.
    Order: semantic (all) → episodic (top-3 by query) → cap to max_chars.
    """
    parts = []
    used = 0

    # Layer 1 — semantic (all memories)
    try:
        conn = get_db()
        mem_rows = conn.execute(
            "SELECT key, value FROM memories ORDER BY updated_at DESC LIMIT 40"
        ).fetchall()
        conn.close()
    except Exception:
        mem_rows = []
    if mem_rows:
        parts.append("KNOWN FACTS ABOUT THE USER (from prior sessions):")
        used += len(parts[-1])
        for r in mem_rows:
            line = f"- {r['key']}: {r['value']}"
            if used + len(line) > max_chars * 0.6:
                break
            parts.append(line)
            used += len(line)

    # Layer 2 — episodic (top-3 relevant summaries)
    if query:
        rel = _retrieve_relevant_summaries(query, k=3)
        if rel:
            parts.append("")
            parts.append("RELEVANT PRIOR CONVERSATIONS:")
            used += len(parts[-1])
            for r in rel:
                block = f"[conv {r['conversation_id']} turns {r['turn_start']}-{r['turn_end']}] {r['summary']}"
                if used + len(block) > max_chars:
                    break
                parts.append(block)
                used += len(block)

    return "\n".join(parts)


def tool_memory_summarize(conversation_id, force=False) -> dict:
    """Force summarization of a conversation. Normally runs automatically."""
    try:
        conversation_id = int(conversation_id)
    except (TypeError, ValueError):
        return {"ok": False, "error": "conversation_id must be an int"}
    try:
        conn = get_db()
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id ASC",
            (conversation_id,),
        ).fetchall()
        # Check if we already summarized
        last = conn.execute(
            "SELECT MAX(turn_end) FROM conversation_summaries WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        conn.close()
    except Exception as e:
        return {"ok": False, "error": str(e)}

    msgs = [dict(r) for r in rows]
    start = (last[0] or 0)
    if not msgs:
        return {"ok": False, "error": "no messages"}
    if start >= len(msgs) and not force:
        return {"ok": True, "action": "already_summarized", "end": start}

    segment = msgs[start:]
    summary = _summarize_segment(segment)
    if not summary:
        return {"ok": False, "error": "summarization returned empty"}
    keywords = _extract_keywords(summary + " " + " ".join(
        str(m.get("content", ""))[:200] for m in segment
    ))
    _store_summary(conversation_id, start, len(msgs), summary, keywords)

    facts = _extract_facts(segment)
    fact_count = 0
    for f in facts:
        _store_fact(f["key"], f["value"])
        fact_count += 1

    return {
        "ok": True,
        "conversation_id": conversation_id,
        "turn_start": start,
        "turn_end": len(msgs),
        "summary": summary,
        "keywords": keywords,
        "facts_added": fact_count,
    }


def tool_web_browse(url, steps=None, wait_ms=1500, screenshot=True) -> dict:
    """
    Browse a URL with headless Chromium and perform a sequence of steps.
    steps: list of dicts, each one of:
      {"type": "click",   "selector": "CSS or text=..."}   - click an element
      {"type": "fill",    "selector": "...", "value": "..."}  - fill an input
      {"type": "wait",    "ms": 1000}                       - wait
      {"type": "wait_for", "selector": "..."}               - wait for element
      {"type": "press",   "key": "Enter"}                   - keyboard
      {"type": "scroll",  "y": 1000}                        - scroll
    Returns page text, title, screenshot path, console log.
    """
    import asyncio as _aio

    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "url must start with http:// or https://"}

    try:
        wait_ms = int(wait_ms)
    except (TypeError, ValueError):
        wait_ms = 1500
    steps = steps or []
    if not isinstance(steps, list):
        return {"ok": False, "error": "steps must be a list"}

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return {"ok": False, "error": "playwright not installed"}

    async def _run():
        console_log = []
        async with async_playwright() as pw:
            _launch_kw = {"headless": True}
            if _SOCKS:
                # Playwright rejects socks5h://; use socks5:// (resolves on proxy)
                _pw_socks = _SOCKS.replace("socks5h://", "socks5://")
                _launch_kw["proxy"] = {"server": _pw_socks}
            try:
                browser = await pw.chromium.launch(**_launch_kw)
            except Exception as e:
                return {"ok": False, "error": f"chromium launch failed: {e}"}
            _ctx_kwargs = {
                "viewport": {"width": 1280, "height": 900},
                "user_agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
            }
            if _INSECURE_SSL:
                _ctx_kwargs["ignore_https_errors"] = True
            if _PROXY_COOKIE:
                _ctx_kwargs["extra_http_headers"] = {"Cookie": _PROXY_COOKIE}
            ctx = await browser.new_context(**_ctx_kwargs)
            page = await ctx.new_page()
            page.on("console", lambda m: console_log.append({"type": m.type, "text": m.text[:200]}))
            step_log = []
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                await browser.close()
                return {"ok": False, "error": f"navigation failed: {e}"}

            await page.wait_for_timeout(wait_ms)

            # Execute steps
            for i, s in enumerate(steps):
                if not isinstance(s, dict):
                    continue
                stype = s.get("type")
                try:
                    if stype == "click":
                        await page.click(s["selector"], timeout=10000)
                        step_log.append({"i": i, "type": "click", "ok": True,
                                         "selector": s["selector"]})
                    elif stype == "fill":
                        await page.fill(s["selector"], s.get("value", ""), timeout=10000)
                        step_log.append({"i": i, "type": "fill", "ok": True,
                                         "selector": s["selector"]})
                    elif stype == "wait":
                        await page.wait_for_timeout(int(s.get("ms", 1000)))
                        step_log.append({"i": i, "type": "wait", "ok": True})
                    elif stype == "wait_for":
                        await page.wait_for_selector(s["selector"], timeout=15000)
                        step_log.append({"i": i, "type": "wait_for", "ok": True,
                                         "selector": s["selector"]})
                    elif stype == "press":
                        await page.keyboard.press(s.get("key", "Enter"))
                        step_log.append({"i": i, "type": "press", "ok": True})
                    elif stype == "scroll":
                        await page.evaluate(f"window.scrollBy(0, {int(s.get('y', 500))})")
                        step_log.append({"i": i, "type": "scroll", "ok": True})
                    else:
                        step_log.append({"i": i, "type": stype, "ok": False,
                                         "error": "unknown step type"})
                except Exception as e:
                    step_log.append({"i": i, "type": stype, "ok": False,
                                     "error": str(e)[:200]})
                    # continue to next step

            # Final extraction
            await page.wait_for_timeout(500)
            try:
                title = await page.title()
            except Exception:
                title = ""
            try:
                body_text = await page.inner_text("body")
            except Exception:
                body_text = ""

            # Screenshot
            shot_path = None
            if screenshot:
                shot_path = f"/tmp/browse_{uuid.uuid4().hex[:8]}.png"
                try:
                    await page.screenshot(path=shot_path, full_page=False)
                except Exception:
                    shot_path = None

            await browser.close()
            return {
                "ok": True,
                "url": url,
                "title": title,
                "text": body_text[:8000],
                "truncated": len(body_text) > 8000,
                "chars_total": len(body_text),
                "steps": step_log,
                "console": console_log[-20:],
                "screenshot": shot_path,
            }

    try:
        return _aio.run(_run())
    except RuntimeError:
        loop = _aio.new_event_loop()
        try:
            return loop.run_until_complete(_run())
        finally:
            loop.close()


import threading as _threading_spawn
_spawn_state = _threading_spawn.local()


def tool_agent_spawn(goal, max_steps=6, allowed_tools=None) -> dict:
    """
    Spawn a focused sub-agent to complete a narrow goal.
    Returns {ok, answer, steps, tool_log}. Depth-limited to 2 levels.
    """
    if not goal or not str(goal).strip():
        return {"ok": False, "error": "goal required"}

    depth = getattr(_spawn_state, "depth", 0)
    if depth >= 2:
        return {"ok": False, "error": "max sub-agent depth reached"}

    try:
        max_steps = int(max_steps)
    except (TypeError, ValueError):
        max_steps = 6
    max_steps = max(1, min(max_steps, 12))

    _spawn_state.depth = depth + 1
    try:
        import requests as _rq, json as _j

        # Build tool subset
        if allowed_tools and isinstance(allowed_tools, list):
            names = [n for n in allowed_tools if n in TOOLS and n != "agent.spawn"]
        else:
            names = [n for n in TOOLS.keys() if n != "agent.spawn"]
        sub_schemas = [
            {"type": "function", "function": {
                "name": s["name"],
                "description": s["description"],
                "parameters": s.get("parameters", {}),
            }}
            for s in TOOL_SCHEMAS if s["name"] in names
        ]

        # Sub-agents inherit the parent's rules but run in focused mode.
        try:
            _parent_prompt = AGENT_SYSTEM_PROMPT
        except NameError:
            _parent_prompt = ""

        sys_prompt = (
            "You are a focused sub-agent spawned by a parent agent. "
            "Complete ONLY the goal below and return one concise answer.\n\n"
            "TOOL SELECTION (critical):\n"
            "- Counting files: use fs.count with a glob pattern like '*.ipynb'. "
            "NEVER use fs.tree or fs.glob for counting — they truncate.\n"
            "- Reading file text: fs.read_text. Notebooks: fs.read_notebook.\n"
            "- Directory listings: fs.list. File metadata: fs.stat.\n"
            "- Web search: web.search then web.fetch on the top result.\n"
            "- Running Python: py.run_code for short scripts, "
            "py.run_and_capture for plots.\n"
            "- Literature: resource.search / resource.read.\n"
            "- Structured data: llm.json with a JSON schema.\n\n"
            "RULES:\n"
            "- Use as few tool calls as possible. 1-3 is typical.\n"
            "- If a tool fails, try ONE alternative, then report the blocker.\n"
            "- Do NOT spawn further sub-agents.\n"
            "- Do NOT write files unless the goal requires it.\n"
            "- Return a short, direct answer as plain text. Never return "
            "'(no answer)'. If you cannot complete, say why in one sentence.\n\n"
            + (_parent_prompt[:1200] if _parent_prompt else "")
            + "\n\nGOAL: " + str(goal)[:1500]
        )

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": str(goal)[:2000]},
        ]
        tool_log = []

        for step in range(max_steps):
            payload = {
                "model": MODEL,
                "messages": messages,
                "temperature": 0.3,
                "max_tokens": 2048,
                "stream": False,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            # FIX: tools on every step so sub-agent can chain calls
            payload["tools"] = sub_schemas
            payload["tool_choice"] = "auto"

            resp = _rq.post(VLLM_URL, json=payload, timeout=180)
            resp.raise_for_status()
            data = resp.json()
            msg = data["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
            tcs = msg.get("tool_calls") or []

            if not tcs:
                parsed = _parse_tool_calls(content)
                if not parsed:
                    _txt = (content or "").strip()
                    _chitchat = re.compile(
                        r"\b(let me|i'?ll|i will|i need to|i should|"
                        r"i'?m going to|i'?m about to|next,? i|first,? i|"
                        r"let'?s)\b", re.IGNORECASE)
                    _is_giveup = (
                        not _txt
                        or _txt == "<task_complete>"
                        or _txt.lower() == "(no answer)"
                    )
                    _is_plan = bool(_chitchat.search(_txt))
                    if _txt and not _is_giveup and not _is_plan:
                        return {"ok": True, "answer": _txt,
                                "steps": step + 1, "tool_log": tool_log}
                    # otherwise: fall through to the nudge path
                    # Empty response — nudge once to answer from tool results
                    if step < max_steps - 1:
                        messages.append({"role": "assistant", "content": content or ""})
                        messages.append({
                            "role": "user",
                            "content": (
                                "You did not call a tool and did not give a "
                                "final answer. Do exactly ONE of these:\n"
                                "  (a) call ONE tool to make progress, OR\n"
                                "  (b) reply with the plain-text answer now.\n"
                                "Do NOT describe what you plan to do. "
                                "Do NOT say 'Let me ...'. Actually do it."
                            ),
                        })
                        continue
                    return {"ok": False, "answer": "(no answer after nudge)",
                            "steps": step + 1, "tool_log": tool_log}

                # Build structured tool_calls from XML so the next message is valid
                tcs = []
                for i, pcall in enumerate(parsed):
                    tcs.append({
                        "id": f"sub_{step}_{i}",
                        "type": "function",
                        "function": {
                            "name": pcall["name"],
                            "arguments": json.dumps(pcall["args"]),
                        },
                    })
                msg = {"role": "assistant", "content": "", "tool_calls": tcs}
            else:
                msg = {"role": "assistant", "content": content, "tool_calls": tcs}

            messages.append(msg)

            for tc in tcs:
                fn = tc.get("function", {})
                name = fn.get("name")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                if name == "agent.spawn":
                    result = {"ok": False, "error": "recursion blocked"}
                else:
                    # Sub-agents write into the parent's run sandbox so the
                    # parent can read their files afterward.
                    _sub_run_id = _spawn_state.parent_run_id if hasattr(_spawn_state, "parent_run_id") else ("sub_" + uuid.uuid4().hex[:8])
                    result = _dispatch_tool(name, args, _sub_run_id)
                tool_log.append({
                    "step": step,
                    "tool": name,
                    "ok": result.get("ok", False),
                    "preview": str(result)[:200],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", "sub"),
                    "content": json.dumps(result)[:6000],
                })

        return {"ok": False, "answer": "(sub-agent hit max steps)",
                "steps": max_steps, "tool_log": tool_log}
    except Exception as e:
        import traceback as _tb, sys as _s
        _tb.print_exc(file=_s.stderr)
        return {"ok": False, "error": f"spawn failed: {e}"}
    finally:
        _spawn_state.depth = depth



def tool_agent_spawn_many(goals, max_workers=3, max_steps=6) -> dict:
    """
    Run multiple sub-agent goals in parallel using a thread pool.
    Each sub-agent tracks its own depth (threading.local), so nesting
    works. Depth-limited to 2, same as agent.spawn.
    Returns {ok, count, wall_seconds, results: [{goal, ok, answer, steps, tool_log}]}.
    """
    import concurrent.futures as _cf

    # Coerce stringified list/dict -> real list. Qwen3 sometimes sends
    # goals as a Python-repr string like "['a', 'b']" instead of ["a","b"].
    if isinstance(goals, str):
        _raw = goals.strip()
        _parsed = None
        try:
            _parsed = json.loads(_raw)
        except Exception:
            try:
                import ast as _ast
                _parsed = _ast.literal_eval(_raw)
            except Exception:
                _parsed = None
        if isinstance(_parsed, str):
            _parsed = [_parsed]
        goals = _parsed

    if isinstance(goals, dict):
        goals = [goals]

    if not goals or not isinstance(goals, list):
        return {"ok": False, "error": "goals must be a non-empty list"}

    # Filter to strings only, drop empties
    goals = [str(g).strip() for g in goals if str(g).strip()]
    if not goals:
        return {"ok": False, "error": "no non-empty goals"}
    if len(goals) > 6:
        return {"ok": False, "error": "max 6 goals per call"}

    try:
        max_workers = int(max_workers)
    except (TypeError, ValueError):
        max_workers = 3
    max_workers = max(1, min(max_workers, len(goals)))

    try:
        max_steps = int(max_steps)
    except (TypeError, ValueError):
        max_steps = 6

    results = [None] * len(goals)
    wall_start = time.time()

    def _run_one(idx_goal):
        idx, g = idx_goal
        try:
            r = tool_agent_spawn(g, max_steps=max_steps)
        except Exception as e:
            r = {"ok": False, "error": f"thread crashed: {e}"}
        return idx, {"goal": g, **r}

    with _cf.ThreadPoolExecutor(max_workers=max_workers) as ex:
        for idx, res in ex.map(_run_one, list(enumerate(goals))):
            results[idx] = res

    wall_s = round(time.time() - wall_start, 2)
    return {
        "ok": True,
        "count": len(results),
        "wall_seconds": wall_s,
        "results": results,
    }


def tool_llm_json(prompt, schema) -> dict:
    """
    Single vLLM call with guided JSON output.
    `schema` is a JSON schema (dict or JSON string) describing the desired
    output shape. Returns the parsed object under .result.
    """
    import requests as _rq, json as _j

    if not prompt or not str(prompt).strip():
        return {"ok": False, "error": "prompt required"}

    if isinstance(schema, str):
        try:
            schema = _j.loads(schema)
        except Exception as e:
            return {"ok": False, "error": f"invalid schema JSON: {e}"}
    if not isinstance(schema, dict):
        return {"ok": False, "error": "schema must be a JSON object"}

    # OpenAI-compatible structured output
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "result",
            "schema": schema,
            "strict": True,
        },
    }

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "user", "content": str(prompt)[:8000]},
        ],
        "temperature": 0.1,
        "max_tokens": 3000,
        "response_format": response_format,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    try:
        r = _rq.post(VLLM_URL, json=payload, timeout=180)
        r.raise_for_status()
        data = r.json()
        content = (data["choices"][0]["message"].get("content") or "").strip()
        try:
            parsed = _j.loads(content)
        except Exception:
            # Try to find JSON inside the response
            import re as _re
            m = _re.search(r"[\{\[].*[\}\]]", content, _re.DOTALL)
            if not m:
                return {"ok": False, "error": "no JSON in response", "raw": content[:500]}
            parsed = _j.loads(m.group(0))
        return {"ok": True, "result": parsed}
    except Exception as e:
        return {"ok": False, "error": f"llm.json failed: {e}"}


def tool_fs_count(pattern, root, max_scan=100000) -> dict:
    """
    Count files matching a glob pattern under a root. Fast and exact.
    Use this for "how many X are there" questions — never use fs.tree.
    """
    if not pattern or not root:
        return {"ok": False, "error": "pattern and root are required"}
    base = _resolve_within(root, READ_JAILS)
    if base is None or not base.is_dir():
        return {"ok": False, "error": "root not allowed or not a directory"}

    count = 0
    sample = []
    truncated = False
    try:
        for f in base.rglob(pattern):
            if any(part in READ_DENY_PARTS for part in f.parts):
                continue
            count += 1
            if len(sample) < 20:
                try:
                    sample.append(str(f.relative_to(base)))
                except Exception:
                    sample.append(str(f))
            if count >= max_scan:
                truncated = True
                break
    except Exception as e:
        return {"ok": False, "error": f"count failed: {e}"}

    return {
        "ok": True,
        "pattern": pattern,
        "root": str(base),
        "count": count,
        "sample": sample,
        "truncated": truncated,
    }


def tool_web_fetch_json(url, path=None) -> dict:
    """
    Fetch a JSON API endpoint and return the parsed object.
    Optionally drill down with a dot-path like 'data.price'.
    """
    import requests as _rq, json as _j

    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "url must be http(s)"}

    headers = {"User-Agent": "Mozilla/5.0 (compatible; qwen-agent/0.1)"}
    if _PROXY_COOKIE:
        headers["Cookie"] = _PROXY_COOKIE
    try:
        resp = _rq.get(url, headers=headers, timeout=30,
                       verify=not _INSECURE_SSL,
                       proxies=_rq_proxies())
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return {"ok": False, "error": f"fetch failed: {e}"}

    if path:
        try:
            cur = data
            for part in str(path).split("."):
                if isinstance(cur, list):
                    cur = cur[int(part)]
                else:
                    cur = cur[part]
            data = cur
        except Exception as e:
            return {"ok": False, "error": f"path lookup failed: {e}", "raw": data}

    return {"ok": True, "url": url, "data": data}


def tool_gpu_status() -> dict:
    try:
        out = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}
    gpus = []
    for line in out.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 6:
            gpus.append({
                "index": int(parts[0]),
                "name": parts[1],
                "mem_total_mib": int(parts[2]),
                "mem_used_mib": int(parts[3]),
                "mem_free_mib": int(parts[4]),
                "util_pct": int(parts[5]),
            })
    return {"ok": True, "gpus": gpus}


# ── Tool registry (the allow-list) ───────────────────────────



# ── Resources: PDFs / notes preprocessed to .txt or .md ──

_RESOURCES_INDEX = None
_RESOURCES_INDEX_MTIME = 0.0


def _load_resources_index():
    """Lazy-load chunked index of RESOURCES_RAW_DIR. Rebuilds on mtime change."""
    global _RESOURCES_INDEX, _RESOURCES_INDEX_MTIME
    if not RESOURCES_RAW_DIR.exists():
        _RESOURCES_INDEX = {}
        return _RESOURCES_INDEX

    try:
        newest = max(
            (p.stat().st_mtime for p in RESOURCES_RAW_DIR.rglob("*") if p.is_file()),
            default=0.0,
        )
    except Exception:
        newest = 0.0

    if _RESOURCES_INDEX is not None and newest <= _RESOURCES_INDEX_MTIME:
        return _RESOURCES_INDEX

    index = {}
    for f in sorted(RESOURCES_RAW_DIR.rglob("*")):
        if not f.is_file():
            continue
        if f.suffix.lower() not in (".txt", ".md"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        chunks = _chunk_text(text, max_chars=2000, overlap=200)
        index[f.stem] = {
            "path": str(f),
            "title": f.stem,
            "chunks": chunks,
        }
    _RESOURCES_INDEX = index
    _RESOURCES_INDEX_MTIME = newest
    return index


def _chunk_text(text, max_chars=2000, overlap=200):
    """Split text into overlapping character chunks."""
    if not text:
        return []
    chunks = []
    i = 0
    while i < len(text):
        chunk = text[i:i + max_chars]
        chunks.append(chunk)
        if i + max_chars >= len(text):
            break
        i += max_chars - overlap
    return chunks


def tool_resource_list() -> dict:
    """List all indexed resources."""
    idx = _load_resources_index()
    return {
        "ok": True,
        "count": len(idx),
        "resources": [
            {"id": k, "title": v["title"], "path": v["path"], "chunks": len(v["chunks"])}
            for k, v in idx.items()
        ],
    }


def tool_resource_search(query: str, k: int = 5) -> dict:
    """Keyword-scored search across indexed resources."""
    idx = _load_resources_index()
    if not idx:
        return {"ok": True, "hits": [], "note": "no resources indexed"}

    try:
        k = int(k)
    except (TypeError, ValueError):
        k = 5
    k = max(1, min(k, 20))

    # Tokenize query
    import re as _re
    terms = [t.lower() for t in _re.findall(r"[A-Za-z0-9_]+", query) if len(t) > 1]
    if not terms:
        return {"ok": False, "error": "no usable terms in query"}

    hits = []
    for doc_id, doc in idx.items():
        for ci, chunk in enumerate(doc["chunks"]):
            low = chunk.lower()
            score = sum(low.count(t) for t in terms)
            if score > 0:
                # Snippet: first occurrence of any term
                snippet = chunk
                for t in terms:
                    p = low.find(t)
                    if p >= 0:
                        snippet = chunk[max(0, p - 80):p + 220]
                        break
                hits.append({
                    "doc_id": doc_id,
                    "title": doc["title"],
                    "chunk_id": ci,
                    "score": score,
                    "snippet": snippet.strip()[:400],
                })

    hits.sort(key=lambda h: -h["score"])
    return {"ok": True, "query": query, "hits": hits[:k]}


def tool_resource_read(doc_id: str, chunk_id: int = 0) -> dict:
    """Read a specific chunk of a resource by doc_id."""
    idx = _load_resources_index()
    if doc_id not in idx:
        return {"ok": False, "error": f"doc_id {doc_id!r} not found"}
    doc = idx[doc_id]
    try:
        chunk_id = int(chunk_id)
    except (TypeError, ValueError):
        chunk_id = 0
    if chunk_id < 0 or chunk_id >= len(doc["chunks"]):
        return {"ok": False, "error": f"chunk_id {chunk_id} out of range (0..{len(doc['chunks'])-1})"}
    return {
        "ok": True,
        "doc_id": doc_id,
        "title": doc["title"],
        "chunk_id": chunk_id,
        "chunk_count": len(doc["chunks"]),
        "text": doc["chunks"][chunk_id],
    }


TOOLS = {
    "resource.list":      tool_resource_list,
    "resource.search":    tool_resource_search,
    "resource.read":      tool_resource_read,
    "resource.add_pdf":   tool_resource_add_pdf,
    "resource.fetch_arxiv": tool_resource_fetch_arxiv,
    "html.test":          tool_html_test,
    "web.search":         tool_web_search,
    "web.fetch":          tool_web_fetch,
    "web.read_pdf":       tool_web_read_pdf,
    "web.browse":         tool_web_browse,
    "web.fetch_json":     tool_web_fetch_json,
    "memory.remember":    tool_memory_remember,
    "memory.recall":      tool_memory_recall,
    "memory.list":        tool_memory_list,
    "memory.summarize":   tool_memory_summarize,
    "agent.spawn":        tool_agent_spawn,
    "agent.spawn_many":   tool_agent_spawn_many,
    "llm.json":           tool_llm_json,
    "fs.tree":            tool_fs_tree,
    "fs.list":            tool_fs_list,
    "fs.stat":            tool_fs_stat,
    "fs.read_text":       tool_fs_read_text,
    "fs.read_image":      tool_fs_read_image,
    "fs.read_notebook":   tool_fs_read_notebook,
    "fs.search":          tool_fs_search,
    "fs.count":           tool_fs_count,
    "fs.render_csv":      tool_fs_render_csv,
    "fs.render_notebook": tool_fs_render_notebook,
    "fs.write_text":      tool_fs_write_text,
    "fs.append_text":     tool_fs_append_text,
    "py.run":             tool_py_run,
    "py.run_and_capture": tool_py_run_and_capture,
    "py.run_code":        tool_py_run_code,
    "gpu.status":         tool_gpu_status,
    "nb.exec":            tool_nb_exec,
    "nb.run_papermill":   tool_nb_run_papermill,
    "nb.extract_values":  tool_nb_extract_values,
    "nb.diff":            tool_nb_diff,
    "task.list":          tool_task_list,
    "task.mark_done":     tool_task_mark_done,
    "nb.write_cell":      tool_nb_write_cell,
    "nb.append_cell":     tool_nb_append_cell,
    "nb.insert_cell":     tool_nb_insert_cell,
    "nb.delete_cell":     tool_nb_delete_cell,
    "nb.summary":         tool_nb_summary,
    "nb.job_start":       tool_nb_job_start,
    "nb.job_status":      tool_nb_job_status,
    "nb.job_stop":        tool_nb_job_stop,
    "nb.job_list":        tool_nb_job_list,
}

# ═════════════════════════════════════════════════════════════
# PHASE 2 — AGENT LOOP
# ═════════════════════════════════════════════════════════════


AGENT_MAX_TOOL_CALLS = 40   # default; can be overridden per-request


AGENT_MAX_WALL_S = 4 * 3600   # 4 hours default


_TOOL_CALL_RX = re.compile(
    r"<tool_call>\s*<function=([A-Za-z0-9_.]+)>\s*(.*?)\s*</function>\s*</tool_call>",
    re.DOTALL,
)


_PARAM_RX = re.compile(
    r"<parameter=([A-Za-z0-9_]+)>\s*(.*?)\s*</parameter>",
    re.DOTALL,
)


def _parse_tool_calls(text: str) -> list[dict]:
    """
    Extract <tool_call> blocks from the model's text.
    Handles nested content, multi-line parameters, and arbitrary characters.
    """
    import re as _re

    calls = []
    # Find each <tool_call>...</tool_call> block, non-greedy
    for m in _re.finditer(
        r"<tool_call>(.*?)</tool_call>",
        text, _re.DOTALL,
    ):
        body = m.group(1)
        # Find function name
        fm = _re.search(r"<function=([A-Za-z0-9_.\-]+)>", body)
        if not fm:
            continue
        name = fm.group(1)

        # Extract parameters: everything between <parameter=NAME> and </parameter>
        # Use a robust approach: split on the opening tag, then find the closing.
        args = {}
        # Walk the body finding paired parameter tags
        param_open = _re.compile(r"<parameter=([A-Za-z0-9_]+)>")
        pos = 0
        while True:
            om = param_open.search(body, pos)
            if not om:
                break
            key = om.group(1)
            val_start = om.end()
            # Find matching close tag
            close = body.find("</parameter>", val_start)
            if close < 0:
                # Unterminated parameter — take everything to end of function
                fend = body.find("</function>", val_start)
                if fend < 0:
                    fend = len(body)
                val = body[val_start:fend]
                pos = len(body)
            else:
                val = body[val_start:close]
                pos = close + len("</parameter>")
            # Trim leading/trailing whitespace that templates often add
            v = val.strip()
            # Strip surrounding single newlines the template injects
            if v.startswith("\n"):
                v = v[1:]
            if v.endswith("\n"):
                v = v[:-1]
            args[key] = v

        calls.append({"name": name, "args": args})

    return calls





def _dispatch_tool(name: str, args: dict, run_id: str) -> dict:
    fn = TOOLS.get(name)
    if fn is None:
        return {"ok": False, "error": f"unknown tool {name}"}
    # Inject run_id where the tool needs it.
    if name in ("fs.write_text", "fs.append_text", "py.run", "py.run_code", "py.run_and_capture"):
        args = {**args, "run_id": run_id}
    try:
        return fn(**args)
    except TypeError as e:
        import traceback as _tb, sys as _s2
        _tb.print_exc(file=_s2.stderr)
        return {"ok": False, "error": f"bad arguments: {e}"}
    except Exception as e:
        import traceback as _tb, sys as _s2
        _tb.print_exc(file=_s2.stderr)
        return {"ok": False, "error": f"tool raised: {e}"}


def agent_stream(request: "ChatRequest", conversation_id: int, bundle: dict):
    """
    Yields SSE frames. Terminates with event: done.
    Bounded by tool-call count, wall clock, and effort budget.
    """
    import time

    run_id = uuid.uuid4().hex[:12]
    run_dir = WRITE_JAIL / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    # ── Conversation bootstrap events ────────────────────────
    conv_payload = {"conversation_id": conversation_id}
    yield ("event: conversation\n"
           f"data: {json.dumps(conv_payload)}\n\n")
    run_payload = {"run_id": run_id, "dir": str(run_dir)}
    yield ("event: run_started\n"
           f"data: {json.dumps(run_payload)}\n\n")
    budget_payload = {
        "effort": bundle["effort"],
        "reason": bundle["reason"],
        "max_tokens": bundle["max_tokens"],
        "escalated": False,
    }
    yield ("event: budget\n"
           f"data: {json.dumps(budget_payload)}\n\n")

    # ── Message history for the agent ────────────────────────
    messages = [{"role": "system", "content": AGENT_SYSTEM_PROMPT}]
    messages.extend(request.messages)

    tool_calls_made = 0
    last_tool_result = None
    deadline = time.time() + AGENT_MAX_WALL_S

    while True:
        if time.time() > deadline:
            phase_payload = {"phase": "timeout"}
            yield ("event: phase\n"
                   f"data: {json.dumps(phase_payload)}\n\n")
            break

        # ── Call vLLM ────────────────────────────────────────
        payload = {
            "model": MODEL,
            "messages": messages,
            "temperature": bundle["temperature"],
            "top_p": bundle["top_p"],
            "max_tokens": bundle["max_tokens"],
            "stream": True,
            "chat_template_kwargs": {
                "enable_thinking": False,
            },
        }

        # Build OpenAI-format tool schemas for vLLM
        vllm_tools = [
            {
                "type": "function",
                "function": {
                    "name": s["name"],
                    "description": s["description"],
                    "parameters": s.get("parameters", {}),
                },
            }
            for s in TOOL_SCHEMAS
        ]
        # Only offer tools on the first call. After that, remove them so
        # the model must answer in text.
        if tool_calls_made == 0:
            payload["tools"] = vllm_tools
            payload["tool_choice"] = "auto"
        print(f"[agent] call #${tool_calls_made} tools={'yes' if tool_calls_made == 0 else 'no'} "
              f"msgs={len(messages)}", file=__import__('sys').stderr)

        # TEMP DEBUG — remove after diagnosis
        import sys
        print(f"[agent] vLLM call: effort={bundle['effort']} "
              f"max_tokens={bundle['max_tokens']} "
              f"ctk={payload.get('chat_template_kwargs')} "
              f"msgs={len(messages)}", file=sys.stderr)

        response = requests.post(VLLM_URL, json=payload, stream=True, timeout=900)
        response.raise_for_status()

        assistant_text_parts = []
        reasoning_parts = []
        tool_calls_acc = {}   # index -> {id, name, arguments}

        try:
            for line in response.iter_lines():
                if not line or not line.startswith(b"data: "):
                    continue
                data = line[6:]
                if data == b"[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("usage"):
                    yield ("event: usage\n"
                           f"data: {json.dumps(chunk['usage'])}\n\n")
                    continue
                if not chunk.get("choices"):
                    continue
                delta = chunk["choices"][0].get("delta", {})
                if delta.get("reasoning"):
                    r = delta["reasoning"]
                    reasoning_parts.append(r)
                    reasoning_payload = {"reasoning": r}
                    yield ("event: reasoning\n"
                           f"data: {json.dumps(reasoning_payload)}\n\n")
                if delta.get("content"):
                    c = delta["content"]
                    assistant_text_parts.append(c)
                    token_payload = {"content": c}
                    yield ("event: token\n"
                           f"data: {json.dumps(token_payload)}\n\n")
                if delta.get("tool_calls"):
                    for tc in delta["tool_calls"]:
                        idx = tc.get("index", 0)
                        slot = tool_calls_acc.setdefault(
                            idx, {"id": None, "name": None, "arguments": ""}
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
        finally:
            response.close()

        assistant_text = "".join(assistant_text_parts)
        # Synthesize tool-call XML from vLLM's structured tool_calls
        # so the existing _parse_tool_calls works unchanged.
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
                    f"<parameter={k}>\n{v}\n</parameter>"
                    for k, v in args.items()
                )
                synthetic.append(
                    f"<tool_call>\n<function={tc['name']}>\n"
                    f"{params}\n</function>\n</tool_call>"
                )
            if synthetic:
                assistant_text = "\n".join(synthetic)
                # do NOT stream this XML to the frontend


        # ── Check for tool calls ─────────────────────────────
        calls = _parse_tool_calls(assistant_text)

        # After the first tool call, if the model re-emits XML or plain
        # text containing <tool_call>, don't execute it. Strip the XML
        # and use any surrounding text; if there's none, force one more
        # text-only turn.
        if tool_calls_made > 0:
            import re as _re
            cleaned = _re.sub(
                r"<tool_call>.*?</tool_call>", "",
                assistant_text, flags=_re.DOTALL
            ).strip()
            # Synthesize an answer if the model produced nothing but XML.
            if not cleaned:
                if isinstance(last_tool_result, dict) and "count" in last_tool_result:
                    cleaned = f"Count: {last_tool_result['count']}"
                elif isinstance(last_tool_result, dict) and "nodes" in last_tool_result:
                    cleaned = (f"Listed {last_tool_result.get('node_count', len(last_tool_result['nodes']))} "
                               f"entries under {last_tool_result.get('root','')}.")
                elif last_tool_result is not None:
                    cleaned = "Tool returned:\n" + json.dumps(last_tool_result)[:1200]
                else:
                    cleaned = "(agent produced no text answer)"
            # Stream the final answer so the browser renders it.
            _tok = {"content": cleaned}
            yield ("event: token\n"
                   f"data: {json.dumps(_tok)}\n\n")
            save_message(conversation_id, "assistant", cleaned,
                         "".join(reasoning_parts) or None)
            yield "event: done\ndata: {}\n\n"
            return

        if not calls:
            # Final answer reached.
            save_message(conversation_id, "assistant", assistant_text,
                         "".join(reasoning_parts) or None)
            yield "event: done\ndata: {}\n\n"
            return

        # ── Execute tool calls ───────────────────────────────
        # OpenAI spec / vLLM requires arguments as a JSON string.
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

        for i, call in enumerate(calls):
            if tool_calls_made >= AGENT_MAX_TOOL_CALLS:
                phase_payload = {"phase": "max_tool_calls_reached"}
                yield ("event: phase\n"
                       f"data: {json.dumps(phase_payload)}\n\n")
                break
            tool_calls_made += 1

            call_payload = {"name": call["name"], "args": call["args"]}
            yield ("event: tool_call\n"
                   f"data: {json.dumps(call_payload)}\n\n")

            result = _dispatch_tool(call["name"], call["args"], run_id)
            last_tool_result = result

            # Truncate large results for the log stream.
            log_result = dict(result)
            if "text" in log_result and len(log_result["text"]) > 2000:
                log_result["text"] = log_result["text"][:2000] + "...[truncated]"
            if "data_url" in log_result:
                log_result["data_url"] = "<image data omitted from event>"

            result_payload = {
                "name": call["name"],
                "ok": result.get("ok", False),
                "result": log_result,
            }
            yield ("event: tool_result\n"
                   f"data: {json.dumps(result_payload)}\n\n")

            # Qwen's template wraps role:"tool" into <tool_response>.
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

    # If we broke out of the loop without a natural finish, save what we have.
    save_message(conversation_id, "assistant",
                 "(agent stopped: limit reached)", None)
    yield "event: done\ndata: {}\n\n"

# ── Tool schemas (for the system prompt) ─────────────────────
#
# These are shown to the model. Keep them terse — they cost tokens.


TOOL_SCHEMAS = [
    {"name": "resource.list", "description": "List all indexed PDFs/notes available for search.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "resource.search", "description": "Keyword-search the indexed literature and notes. Returns snippets with doc_id and chunk_id.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string"},
         "k": {"type": "integer", "default": 5}},
         "required": ["query"]}},
    {"name": "resource.read", "description": "Read a full chunk from a resource. Use the doc_id and chunk_id returned by resource.search.",
     "parameters": {"type": "object", "properties": {
         "doc_id": {"type": "string"},
         "chunk_id": {"type": "integer", "default": 0}},
         "required": ["doc_id"]}},
    {"name": "fs.tree", "description": "List a directory tree (text/notebook/image/dir nodes only; binaries elided).",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "depth": {"type": "integer", "default": 2}},
         "required": ["path"]}},
    {"name": "fs.list", "description": "List one directory's entries with sizes.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"]}},
    {"name": "fs.stat", "description": "Metadata for one file or dir.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"]}},
    {"name": "fs.read_text", "description": "Read a text file (capped at 256 KB).",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "max_bytes": {"type": "integer", "default": 262144}},
         "required": ["path"]}},
    {"name": "fs.read_image", "description": "Load an image (PNG/JPG). The model will SEE it.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
         "required": ["path"]}},
    {"name": "fs.read_notebook", "description": "Read cells of an .ipynb notebook. Use start/count to page through large notebooks.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"},
         "start": {"type": "integer", "default": 0},
         "count": {"type": "integer", "default": 40}},
         "required": ["path"]}},
    {"name": "fs.search", "description": "Regex search across text files under a directory.",
     "parameters": {"type": "object", "properties": {
         "pattern": {"type": "string"}, "root": {"type": "string"},
         "glob": {"type": "string", "default": "**/*"}},
         "required": ["pattern", "root"]}},
    {"name": "fs.write_text", "description": "Write a file inside the current run's sandbox (runs/<run_id>/).",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "content": {"type": "string"}},
         "required": ["path", "content"]}},
    {"name": "py.run_code", "description": "Run a Python code string directly. Use for quick scripts and plots. Captures matplotlib figures.",
     "parameters": {"type": "object", "properties": {
         "code": {"type": "string"},
         "timeout_s": {"type": "integer", "default": 300}},
         "required": ["code"]}},
    {"name": "py.run_and_capture", "description": "Run a Python script and capture matplotlib/Plotly figures. Use this for any task involving plots, graphs, or visualizations. Returns stdout/stderr plus base64-encoded PNG images of every figure produced.",
     "parameters": {"type": "object", "properties": {
         "script_path": {"type": "string"},
         "timeout_s": {"type": "integer", "default": 300}},
         "required": ["script_path"]}},
    {"name": "fs.append_text", "description": "Append to a file inside the current run's sandbox.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "content": {"type": "string"}},
         "required": ["path", "content"]}},
    {"name": "nb.exec", "description": "Execute a Jupyter notebook cell-by-cell. Returns per-cell stdout, stderr, errors, and base64 figures. Use this to run and validate notebooks.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"},
         "timeout_s": {"type": "integer", "default": 1800},
         "stop_on_error": {"type": "boolean", "default": True}},
         "required": ["path"]}},
    {"name": "nb.run_papermill", "description": "Execute a notebook with papermill. Supports parameters. Returns per-cell outputs.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"},
         "output_path": {"type": "string"},
         "params": {"type": "object"},
         "timeout_s": {"type": "integer", "default": 1800}},
         "required": ["path"]}},
    {"name": "nb.extract_values", "description": "Extract numeric values from an executed notebook.",
     "parameters": {"type": "object", "properties": {
         "output_path": {"type": "string"}},
         "required": ["output_path"]}},
    {"name": "nb.diff", "description": "Compare two executed notebooks, list per-cell output differences.",
     "parameters": {"type": "object", "properties": {
         "baseline_path": {"type": "string"},
         "rerun_path": {"type": "string"}},
         "required": ["baseline_path", "rerun_path"]}},
    {"name": "task.list", "description": "Read the task list. Returns next pending task.",
     "parameters": {"type": "object", "properties": {"tasks_file": {"type": "string"}}, "required": ["tasks_file"]}},
    {"name": "task.mark_done", "description": "Mark a task complete.",
     "parameters": {"type": "object", "properties": {
         "tasks_file": {"type": "string"}, "task_id": {"type": "string"}},
         "required": ["tasks_file", "task_id"]}},
    {"name": "nb.summary", "description": "List all cells in a notebook with head text and output counts.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "nb.write_cell", "description": "Replace the source of a notebook cell by index. Clears that cell's outputs.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "index": {"type": "integer"}, "source": {"type": "string"}},
         "required": ["path", "index", "source"]}},
    {"name": "nb.append_cell", "description": "Append a new cell to a notebook.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "source": {"type": "string"},
         "cell_type": {"type": "string", "default": "code"}},
         "required": ["path", "source"]}},
    {"name": "nb.insert_cell", "description": "Insert a new cell at a specific index.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "index": {"type": "integer"},
         "source": {"type": "string"}, "cell_type": {"type": "string", "default": "code"}},
         "required": ["path", "index", "source"]}},
    {"name": "nb.delete_cell", "description": "Delete a cell by index.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "index": {"type": "integer"}},
         "required": ["path", "index"]}},
    {"name": "nb.job_start", "description": "Start a notebook running in the BACKGROUND. Returns immediately with a job_id. Use nb.job_status to poll.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"},
         "params": {"type": "object"},
         "output_path": {"type": "string"},
         "start_at_cell": {"type": "integer"}},
         "required": ["path"]}},
    {"name": "nb.job_status", "description": "Poll a background job. Returns status, cells_done, error, log_tail.",
     "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
    {"name": "nb.job_stop", "description": "Stop a running background job (SIGTERM then SIGKILL).",
     "parameters": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
    {"name": "nb.job_list", "description": "List recent background jobs.",
     "parameters": {"type": "object", "properties": {"limit": {"type": "integer", "default": 20}}}},
    {"name": "resource.add_pdf", "description": "Extract text from a local PDF and add it to the searchable resource index.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "doc_id": {"type": "string"}}, "required": ["path"]}},
    {"name": "resource.fetch_arxiv", "description": "Search arXiv, download PDFs, and index them for search. Requires internet.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string"}, "max_results": {"type": "integer", "default": 3}}, "required": ["query"]}},
    {"name": "html.test", "description": "Load an HTML file or URL in headless Chromium. Returns console errors, page errors, title, and a screenshot.",
     "parameters": {"type": "object", "properties": {
         "path_or_url": {"type": "string"}, "wait_ms": {"type": "integer", "default": 1500}},
         "required": ["path_or_url"]}},
    {"name": "web.search", "description": "Search the web via DuckDuckGo. Returns titles + URLs + snippets.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string"}, "k": {"type": "integer", "default": 5}}, "required": ["query"]}},
    {"name": "web.fetch", "description": "Fetch a URL and return clean text (HTML stripped).",
     "parameters": {"type": "object", "properties": {
         "url": {"type": "string"}, "max_chars": {"type": "integer", "default": 8000}}, "required": ["url"]}},
    {"name": "web.read_pdf", "description": "Download a PDF from a URL and add it to the resource index.",
     "parameters": {"type": "object", "properties": {
         "url": {"type": "string"}, "doc_id": {"type": "string"}}, "required": ["url"]}},
    {"name": "memory.remember", "description": "Store a fact about the user or the project. Use short snake_case keys (user_name, project_language, preferred_plot_style).",
     "parameters": {"type": "object", "properties": {
         "key": {"type": "string"}, "value": {"type": "string"}}, "required": ["key", "value"]}},
    {"name": "memory.recall", "description": "Search stored memories by substring.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "memory.list", "description": "List all stored memories.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "memory.summarize", "description": "Force summarization of a conversation. Normally runs automatically every 8 turns.",
     "parameters": {"type": "object", "properties": {
         "conversation_id": {"type": "integer"},
         "force": {"type": "boolean", "default": False}},
         "required": ["conversation_id"]}},
    {"name": "web.browse", "description": "Browse a URL with a headless browser and perform steps (click, fill, wait). Returns page text, title, and a screenshot. Use this for JS-rendered pages or when web.fetch isn't enough.",
     "parameters": {"type": "object", "properties": {
         "url": {"type": "string"},
         "steps": {"type": "array", "items": {"type": "object"}},
         "wait_ms": {"type": "integer", "default": 1500},
         "screenshot": {"type": "boolean", "default": True}},
         "required": ["url"]}},
    {"name": "agent.spawn", "description": "Spawn a focused sub-agent for a narrow goal. Returns the sub-agent's final answer. Use for parallel exploration or when a task has a clear sub-goal.",
     "parameters": {"type": "object", "properties": {
         "goal": {"type": "string"},
         "max_steps": {"type": "integer", "default": 6},
         "allowed_tools": {"type": "array", "items": {"type": "string"}}},
         "required": ["goal"]}},
    {"name": "agent.spawn_many", "description": "Run multiple independent sub-agent goals in PARALLEL using a thread pool. Much faster than calling agent.spawn several times in a row. Use only when the goals truly do not depend on each other (e.g. count files, fetch a price, summarize a doc). Each goal is a short self-contained instruction. Returns per-goal results plus total wall time.",
     "parameters": {"type": "object", "properties": {
         "goals": {"type": "array", "items": {"type": "string"},
                    "description": "1-6 independent goals. Each runs in its own thread."},
         "max_workers": {"type": "integer", "default": 3,
                         "description": "Concurrent workers, default 3, max 6."},
         "max_steps": {"type": "integer", "default": 6,
                        "description": "Steps per sub-agent."}},
         "required": ["goals"]}},
    {"name": "llm.json", "description": "Call the LLM once with guided JSON output. Provide a JSON schema to get structured data back. Use for extracting fields from text, classifying, or generating structured data.",
     "parameters": {"type": "object", "properties": {
         "prompt": {"type": "string"},
         "schema": {"type": "object"}},
         "required": ["prompt", "schema"]}},
    {"name": "fs.count", "description": "Count files matching a glob pattern under a directory. USE THIS for any 'how many X' question. Never use fs.tree for counting.",
     "parameters": {"type": "object", "properties": {
         "pattern": {"type": "string"},
         "root": {"type": "string"}},
         "required": ["pattern", "root"]}},
    {"name": "web.fetch_json", "description": "Fetch a JSON API endpoint. Returns the parsed object. Use for REST APIs (e.g., api.coingecko.com). Optional dot-path to drill down.",
     "parameters": {"type": "object", "properties": {
         "url": {"type": "string"},
         "path": {"type": "string"}}, "required": ["url"]}},
    {"name": "py.run", "description": "Execute a .py file inside the current run's sandbox. CPU only by default.",
     "parameters": {"type": "object", "properties": {
         "script_path": {"type": "string"},
         "timeout_s": {"type": "integer", "default": 300}},
         "required": ["script_path"]}},
    {"name": "gpu.status", "description": "Current GPU memory and utilization.",
     "parameters": {"type": "object", "properties": {}}},
]

# ═════════════════════════════════════════════════════════════
# RUN PERSISTENCE
# ═════════════════════════════════════════════════════════════
