"""UI support endpoints: model health and GPU stats. Read-only."""
from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from typing import Any

import httpx
from fastapi import APIRouter

from model_router import UPSTREAMS

log = logging.getLogger("ui_api")
router = APIRouter(prefix="/api")

LABELS = {"qwen4": "Qwen4 35B-A3B", "qwen27b": "Qwen 27B"}


def _base(url: str) -> str:
    return url.split("/v1/")[0]


async def _probe(client: httpx.AsyncClient, model_id: str, spec: Any) -> dict[str, Any]:
    t0 = time.perf_counter()
    online = False
    try:
        r = await client.get(_base(spec.url) + "/v1/models")
        online = r.status_code == 200
    except Exception:
        pass
    return {
        "id": model_id,
        "label": LABELS.get(model_id, model_id),
        "online": online,
        "latency_ms": round((time.perf_counter() - t0) * 1000) if online else None,
    }


@router.get("/models")
async def models() -> dict[str, Any]:
    # trust_env=False: never route local probes through the SOCKS proxy
    async with httpx.AsyncClient(timeout=httpx.Timeout(1.5), trust_env=False) as client:
        results = await asyncio.gather(*[_probe(client, k, v) for k, v in UPSTREAMS.items()])
    return {"models": list(results)}


_cache: dict[str, Any] = {"t": 0.0, "v": None}


def _int(x: str) -> int:
    try:
        return int(float(x))
    except ValueError:
        return 0


def _gpus_sync() -> list[dict[str, Any]]:
    out = subprocess.run(
        ["nvidia-smi",
         "--query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu",
         "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=3, check=True,
    ).stdout
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 6:
            continue
        gpus.append({
            "index": _int(p[0]), "name": p[1],
            "mem_used_mb": _int(p[2]), "mem_total_mb": _int(p[3]),
            "util_pct": _int(p[4]), "temp_c": _int(p[5]),
        })
    return gpus


@router.get("/system")
async def system() -> dict[str, Any]:
    if _cache["v"] is not None and time.time() - _cache["t"] < 2.0:
        return _cache["v"]
    try:
        val: dict[str, Any] = {"gpus": await asyncio.to_thread(_gpus_sync)}
    except Exception as e:  # nvidia-smi missing or slow
        log.warning("nvidia-smi failed: %s", e)
        val = {"gpus": [], "error": str(e)}
    _cache.update(t=time.time(), v=val)
    return val
