# Deployment

Runtime configuration, ports, and startup sequence for the Flair2 Local AI Agent.

---

## Runtime Stack

### Base System
- **OS:** Ubuntu 22.04 LTS
- **Python:** 3.10.12
- **Node.js:** Latest LTS (for Vite frontend)

### ML Stack
- **PyTorch:** 2.13.0+cu129
- **vLLM:** 0.27.1+cu129
- **CUDA:** 12.9 user-space toolkit (not system-wide 13.1)

### Hardware
- **GPUs:** NVIDIA L40S × 2 (46 GB VRAM each)
- **CPU:** Intel Xeon Silver 4514Y
- **RAM:** 125 GB
- **Storage:** 7.3 TB `/data` partition

---

## Primary Model: Qwen3.8-27B-FP8

**Inference engine:** vLLM  
**Serving mode:** Tensor parallelism across 2 GPUs  
**Context length:** 32,768 tokens  
**Port:** 8002

### vLLM Configuration
```bash
python -m vllm.entrypoints.openai.api_server \
  --model ./ \
  --served-model-name qwen4 \
  --host 0.0.0.0 \
  --port 8002 \
  --tensor-parallel-size 2 \
  --max-model-len 32768 \
  --gpu-memory-utilization 0.95
```

---

## Secondary Model: Qwen4-35B-A3B (Experimental)

**Inference engine:** llama.cpp (compiled from source b13040)  
**Model:** Qwen4-35B-A3B-GGUF (UD-Q4_K_XL quantization)  
**Hardware:** 1 × NVIDIA L40S (GPU 0 isolated)  
**CUDA:** User-space 12.9 unified layout (cuBLAS + CCCL injected)  
**Port:** 8012

### llama.cpp Configuration
```bash
export CUDA_HOME=/data/.../cuda-12.9-unified
export LD_LIBRARY_PATH=$CUDA_HOME/lib64:$LD_LIBRARY_PATH
export CUDA_VISIBLE_DEVICES=0
export CUDA_DEVICE_ORDER=PCI_BUS_ID

./llama-server \
  --model ./qwen4-35b-a3b-ud-q4_k_xl.gguf \
  --host 0.0.0.0 \
  --port 8012 \
  --n-gpu-layers 999 \
  --ctx-size 32768
```

See [QWEN4-MIGRATION.md](./QWEN4-MIGRATION.md) for the full air-gapped migration story.

---

## Port Map

| Service | Port | Description |
|---|---:|---|
| **Frontend** | 5173 | React + Vite dev server |
| **FastAPI Backend** | 8003 | Agent runtime, tool dispatch, SSE streaming |
| **vLLM (27B)** | 8002 | Primary model inference |
| **llama.cpp (35B)** | 8012 | Secondary model inference (experimental) |

---

## Environment Variables

### Proxy Configuration (Critical for Air-Gapped Server)
```bash
export SOCKS_PROXY=socks5h://localhost:1080
export ALL_PROXY=socks5h://localhost:1080
export HTTPS_PROXY=socks5h://localhost:1080
export HTTP_PROXY=socks5h://localhost:1080
export https_proxy=socks5h://localhost:1080
export http_proxy=socks5h://localhost:1080
export NO_PROXY=localhost,127.0.0.1,10.0.0.0/8
```

**Why all seven?** Different libraries read different env vars. `NO_PROXY` is critical to prevent local calls (backend → vLLM) from being routed through the SOCKS proxy.

### CUDA Configuration
```bash
export CUDA_HOME=/data/govindu.srimaan/summer-project/cuda-12.9-unified
export LD_LIBRARY_PATH=$CUDA_HOME/lib64:$LD_LIBRARY_PATH
```

**Why user-space?** System-wide CUDA 13.1 is incompatible with the active NVIDIA 570 driver (supports 12.8). We use a unified CUDA 12.9 toolkit with injected headers.

### Cache Directories
```bash
export HF_HOME=/data/govindu.srimaan/.cache/huggingface
export PIP_CACHE_DIR=/data/govindu.srimaan/.cache/pip
export TRITON_CACHE_DIR=/data/govindu.srimaan/.cache/triton
export VLLM_CACHE_DIR=/data/govindu.srimaan/.cache/vllm
```

**Why redirect?** Root partition is 95% full. All caches must go to `/data` to prevent OS crashes.

---

## Startup Sequence

### 1. Start vLLM (Primary Model)
```bash
source /data/govindu.srimaan/summer-project/vllm-env/bin/activate

python -m vllm.entrypoints.openai.api_server \
  --model ./ \
  --served-model-name qwen4 \
  --host 0.0.0.0 \
  --port 8002 \
  --tensor-parallel-size 2 \
  --max-model-len 32768 \
  --gpu-memory-utilization 0.95
```

**Verify:**
```bash
curl -s http://localhost:8002/v1/models | python3 -m json.tool
```

### 2. Start FastAPI Backend
```bash
cd /data/govindu.srimaan/summer-project/agent/backend

# Export proxy environment variables
export SOCKS_PROXY=socks5h://localhost:1080
export ALL_PROXY=socks5h://localhost:1080
export HTTPS_PROXY=socks5h://localhost:1080
export HTTP_PROXY=socks5h://localhost:1080
export https_proxy=socks5h://localhost:1080
export http_proxy=socks5h://localhost:1080
export NO_PROXY=localhost,127.0.0.1,10.0.0.0/8

# Start backend
python -m uvicorn main:app --host 0.0.0.0 --port 8003 --reload
```

**Verify:**
```bash
curl -s http://localhost:8003/health
```

### 3. Start Vite Frontend
```bash
cd /data/govindu.srimaan/summer-project/agent/frontend

npx vite --host
```

**Access:** `http://10.0.62.234:5173` (from Mac browser)

---

## Air-Gapped Constraints

The server is air-gapped with the following restrictions:

- ❌ No Docker
- ❌ No Conda
- ❌ No Slurm
- ❌ No `sudo`
- ❌ No unrestricted internet
- ✅ SOCKS proxy on `localhost:1080` (SSH `-D 1080` tunnel)
- ✅ User-space installations only
- ✅ Pre-staged Node dependencies

### Workarounds

**Node dependencies:**
No `npm install` on the server. All `node_modules` must be pre-staged on a local machine and transferred via `rsync`.

**Python packages:**
Install via `pip` with proxy:
```bash
pip install --proxy socks5h://localhost:1080 package_name
```

**CUDA compatibility:**
Use user-space CUDA 12.9 toolkit with explicit `LD_LIBRARY_PATH` to bypass system-wide CUDA 13.1.

---

## Health Checks

### vLLM Health
```bash
curl -s http://localhost:8002/v1/models | python3 -m json.tool
```

Expected: JSON with model information.

### Backend Health
```bash
curl -s http://localhost:8003/health
```

Expected: `{"status": "ok"}`

### Frontend Health
Open `http://10.0.62.234:5173` in browser.

Expected: Chat interface loads.

### End-to-End Test
```bash
curl -X POST http://localhost:8003/api/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Hello"}]}'
```

Expected: SSE stream with `data: {"token": "..."}` frames.

---

## Troubleshooting

### Port Already in Use
```bash
# Find process using port 8003
ss -tlnp | grep 8003

# Kill the process
kill -9 <PID>

# Or use fuser
fuser -k 8003/tcp
```

### CUDA Errors
Ensure `LD_LIBRARY_PATH` points to user-space CUDA 12.9, not system-wide CUDA 13.1:
```bash
echo $LD_LIBRARY_PATH
# Should show /data/.../cuda-12.9-unified/lib64
```

### Proxy Errors
Ensure `NO_PROXY` includes localhost to prevent local calls from being routed through SOCKS:
```bash
echo $NO_PROXY
# Should show localhost,127.0.0.1,10.0.0.0/8
```

### Frontend Blank Page
Check browser console for errors. Common issues:
- `crypto.randomUUID is not a function` → Use fallback (already fixed in code)
- `Failed to fetch` → Backend not running or proxy misconfigured
- `404 Not Found` → Vite proxy not forwarding correctly

---

## Known Issues

### 1. Root Partition 95% Full
All caches must be redirected to `/data` to prevent OS crashes. This is configured via environment variables.

### 2. GPU 1 is Shared
Another user (harsh.jha) actively uses GPU 1 for training. All deployments must strictly isolate to GPU 0 when using the secondary model.

### 3. CUDA Mismatch
System-wide CUDA 13.1 is incompatible with NVIDIA 570 driver (supports 12.8). Must use user-space CUDA 12.9 and explicitly `unset LD_LIBRARY_PATH` in some contexts.

### 4. Air-Gapped Networking
No direct internet. Outbound access only via SOCKS proxy on `localhost:1080`. All proxy environment variables must be exported.

---

## Deployment Checklist

Before starting:
- [ ] Virtual environment activated
- [ ] Proxy environment variables exported
- [ ] CUDA environment variables set
- [ ] Cache directories redirected to `/data`
- [ ] vLLM model weights present
- [ ] Frontend `node_modules` pre-staged

Startup order:
1. [ ] Start vLLM on port 8002
2. [ ] Verify vLLM health
3. [ ] Start FastAPI backend on port 8003
4. [ ] Verify backend health
5. [ ] Start Vite frontend on port 5173
6. [ ] Access frontend in browser
7. [ ] Test end-to-end chat

---

## For Recruiters

This deployment demonstrates practical experience with:

- **Local LLM deployment:** vLLM serving, tensor parallelism, GPU memory management
- **Air-gapped infrastructure:** SOCKS proxy plumbing, pre-staged dependencies, user-space installations
- **CUDA compatibility:** User-space toolkit construction, driver compatibility workarounds
- **Constraint-driven design:** No Docker, no `sudo`, limited storage, shared GPUs
- **Full-stack deployment:** FastAPI backend, React frontend, SSE streaming
- **Observability:** Health checks, troubleshooting, debugging

The deployment is not just "run a model" — it's a carefully engineered system built under real constraints.
