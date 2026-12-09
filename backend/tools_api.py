"""tools_api.py - sandboxed Python execution + capability probe for the Flair2 UI."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import secrets
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api")

ROOT = Path("/data/govindu.srimaan/summer-project/agent")
WORK_ROOT = ROOT / "sandbox"
WORK_ROOT.mkdir(parents=True, exist_ok=True)
(WORK_ROOT / ".mpl").mkdir(exist_ok=True)
TOKEN_FILE = ROOT / "backend" / ".exec_token"
SANDBOX_PY = os.environ.get("SANDBOX_PY", sys.executable)
LLAMA_URL = os.environ.get("LLAMA_URL", "http://127.0.0.1:8012")

MAX_FILE = 8 * 1024 * 1024
MAX_FILES = 8
MAX_TEXT = 20_000
ALLOWED = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".mp4", ".webm", ".csv", ".txt", ".json"}
_sem = asyncio.Semaphore(2)


def _load_token() -> str:
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(18))
        TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


TOKEN = _load_token()

RUNNER = r'''
import sys, traceback, runpy
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except Exception:
    plt = None
_n = [0]
def _save():
    if plt is None:
        return
    for num in plt.get_fignums():
        _n[0] += 1
        plt.figure(num).savefig("figure_%02d.png" % _n[0], dpi=130, bbox_inches="tight")
    plt.close("all")
if plt is not None:
    plt.show = lambda *a, **k: _save()
code = 0
try:
    runpy.run_path("main.py", run_name="__main__")
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
except BaseException as e:
    tb = e.__traceback__
    while tb is not None and not tb.tb_frame.f_code.co_filename.endswith("main.py"):
        tb = tb.tb_next
    traceback.print_exception(type(e), e, tb)
    code = 1
finally:
    try:
        _save()
    except Exception:
        pass
sys.exit(code)
'''


class ExecReq(BaseModel):
    code: str = Field(max_length=100_000)
    timeout: int = Field(default=30, ge=1, le=120)


_NETNS: bool | None = None


async def _netns_ok() -> bool:
    """True if `unshare -rn` works (unprivileged network namespace => no network for user code)."""
    global _NETNS
    if _NETNS is None:
        if not shutil.which("unshare"):
            _NETNS = False
        else:
            try:
                p = await asyncio.create_subprocess_exec(
                    "unshare", "-rn", "true",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                _NETNS = (await asyncio.wait_for(p.wait(), 5)) == 0
            except Exception:
                _NETNS = False
    return _NETNS


def _env(work: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(work),
        "TMPDIR": str(work),
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(WORK_ROOT / ".mpl"),
        "XDG_CACHE_HOME": "/data/govindu.srimaan/.cache",
        "CUDA_VISIBLE_DEVICES": "",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OMP_NUM_THREADS": "4",
        "OPENBLAS_NUM_THREADS": "4",
        "MKL_NUM_THREADS": "4",
        "LANG": "C.UTF-8",
    }


def _clip(b: bytes, tail: bool = False) -> str:
    s = b.decode("utf-8", errors="replace")
    if len(s) <= MAX_TEXT:
        return s
    return ("...[truncated]\n" + s[-MAX_TEXT:]) if tail else (s[:MAX_TEXT] + "\n...[truncated]")


@router.post("/exec")
async def exec_code(req: ExecReq, x_flair_token: str = Header(default="")):
    if not secrets.compare_digest(x_flair_token.encode(), TOKEN.encode()):
        raise HTTPException(401, "bad or missing exec token")
    async with _sem:
        work = Path(tempfile.mkdtemp(dir=WORK_ROOT))
        try:
            (work / "main.py").write_text(req.code)
            (work / "_runner.py").write_text(RUNNER)
            net = await _netns_ok()
            inner = (["unshare", "-rn"] if net else []) + [SANDBOX_PY, "_runner.py"]
            limits = f'ulimit -t {req.timeout + 5} -v 12582912 -f 204800 -c 0; exec "$@"'
            t0 = time.time()
            proc = await asyncio.create_subprocess_exec(
                "bash", "-c", limits, "_", *inner,
                cwd=str(work), env=_env(work),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True)
            timed_out = False
            try:
                out, err = await asyncio.wait_for(proc.communicate(), req.timeout)
            except asyncio.TimeoutError:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                out, err = await proc.communicate()
            ms = int((time.time() - t0) * 1000)

            files, seen = [], set()
            for p in sorted(work.iterdir()):
                if not p.is_file() or p.name in ("main.py", "_runner.py"):
                    continue
                if p.suffix.lower() not in ALLOWED or p.stat().st_size > MAX_FILE:
                    continue
                data = p.read_bytes()
                h = hashlib.md5(data).hexdigest()
                if h in seen:
                    continue
                seen.add(h)
                mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                files.append({"name": p.name, "mime": mime, "b64": base64.b64encode(data).decode()})
                if len(files) >= MAX_FILES:
                    break

            code = proc.returncode if proc.returncode is not None else -1
            return {
                "ok": code == 0 and not timed_out,
                "exit_code": code,
                "timed_out": timed_out,
                "stdout": _clip(out),
                "stderr": _clip(err, tail=True),
                "ms": ms,
                "files": files,
                "net_isolated": net,
            }
        finally:
            shutil.rmtree(work, ignore_errors=True)


PROBE = ("import importlib.util as u,json;"
         "print(json.dumps({m:u.find_spec(m) is not None for m in "
         "['numpy','matplotlib','scipy','sympy','pandas','PIL']}))")
_caps: tuple[float, dict] | None = None


@router.get("/capabilities")
async def capabilities():
    global _caps
    if _caps and time.time() - _caps[0] < 30:
        return _caps[1]
    libs: dict = {}
    try:
        p = await asyncio.create_subprocess_exec(
            SANDBOX_PY, "-c", PROBE, env=_env(WORK_ROOT),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(p.communicate(), 15)
        libs = json.loads(out.decode() or "{}")
    except Exception:
        pass
    vision, n_ctx = None, None
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=2.0) as c:
            j = (await c.get(f"{LLAMA_URL}/props")).json()
            m = j.get("modalities")
            if isinstance(m, dict):
                vision = bool(m.get("vision"))
            n_ctx = (j.get("default_generation_settings") or {}).get("n_ctx")
    except Exception:
        pass
    data = {
        "vision": {"qwen4": vision},
        "n_ctx": n_ctx,
        "exec": {
            "python": SANDBOX_PY,
            "libs": libs,
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "net_isolated": await _netns_ok(),
        },
    }
    _caps = (time.time(), data)
    return data
