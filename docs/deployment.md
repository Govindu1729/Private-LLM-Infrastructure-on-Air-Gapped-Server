# Deployment

## Runtime

- Ubuntu 22.04 LTS
- Python 3.10.12
- PyTorch 2.13.0+cu129
- vLLM 0.27.1+cu129
- CUDA 12.9 user-space toolkit
- NVIDIA L40S × 2

## Qwen4 Single-GPU Runtime (Experimental)

- Runtime: llama.cpp (compiled from source b13040)
- Model: Qwen4-35B-A3B-GGUF (UD-Q4_K_XL)
- Hardware: 1 × NVIDIA L40S (GPU 0 isolated)
- CUDA: User-space 12.9 unified layout (cuBLAS + CCCL injected)

## Ports

| Service | Port |
|---|---:|
| Frontend | 5173 |
| FastAPI | 8003 |
| vLLM (Qwen3.8 27B) | 8002 |
| llama.cpp (Qwen4 35B) | 8012 |

## Startup order

1. vLLM
2. FastAPI
3. React/Vite frontend
