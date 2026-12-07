# Qwen4-35B-A3B Single-GPU Migration (Air-Gapped)

## Objective
Deploy the newly released **Qwen4-35B-A3B** (Mixture-of-Experts, 35B total, 3B active parameters) on a single NVIDIA L40S (46 GB VRAM) using `llama.cpp`, while keeping the existing dual-GPU Qwen3.8-27B-FP8 stack untouched for parallel benchmarking.

## The GLIBC Mismatch
The official `llama.cpp` pre-built Linux binaries (e.g., `llama-b13040-bin-ubuntu-cuda-12.8-x64.tar.gz`) are compiled on Ubuntu 24.04, requiring `GLIBC_2.38`. Flair2 runs **Ubuntu 22.04 LTS**, which ships with `GLIBC 2.35`.
Because the server strictly forbids `sudo` or `Docker`, we could not upgrade the system's `libc` or run the binary inside a container.

**Solution:** Compile `llama.cpp` entirely from source in user-space on Flair2, linking against the native `GLIBC 2.35`.

## User-Space CUDA 12.9 Unification
The server's system-wide CUDA 13.1 installation is incompatible with the active NVIDIA 570 driver (which supports CUDA 12.8). The previous 27B vLLM stack relied on a fragmented, user-space CUDA 12.9 toolkit (`cuda_cudart`, `cuda_nvcc`, `libcurand`).
`cmake` failed to find the toolkit because the unpacked packages lacked standard `bin/`, `lib64/`, and `include/` layouts.

**Solution:** Created a unified symlink tree (`cuda-12.9-unified/`):
1. Linked `cuda_nvcc/bin` and `cuda_nvcc/nvvm` to provide the compiler and `cicc`.
2. Linked `cuda_cudart` and `libcurand` targets into `lib64/`.
3. Injected missing `libcublas` runtime and stub libraries extracted from NVIDIA's Ubuntu 22.04 `.deb` packages.
4. Injected missing `cuda_cccl` (CUDA C++ Core Libraries) headers to satisfy `<cub/cub.cuh>` and `<thrust/>` dependencies required by `ggml-cuda`.

## Air-Gapped Transfer Pipeline
Because Flair2 is air-gapped, all assets were downloaded on a local Mac and transferred via `rsync`:
1. Downloaded `cmake` (Linux x86_64) and `llama.cpp` source tarball on Mac.
2. Downloaded `libcublas-12-9`, `libcublas-dev-12-9`, and `cuda-cccl-12-9` `.deb` packages on Mac.
3. Extracted `.deb` payloads using `ar` and `tar`.
4. Synced the unified CUDA headers/libs, the CMake binary, and the source code to `/data/govindu.srimaan/summer-project/single-gpu/`.
5. Downloaded the 36 GB `unsloth/Qwen4-35B-A3B-GGUF` weights (UD-Q4_K_XL quantization) and transferred them via `rsync`.

## Compilation & Isolation
The build was executed using 16 cores (`cmake --build build --config Release -j 16`).
To ensure the compiled `llama-server` bypasses the contaminated system CUDA and isolates to **GPU 0**, the launch script explicitly sets:
```bash
export CUDA_HOME=/data/.../cuda-12.9-unified
export LD_LIBRARY_PATH=$CUDA_HOME/lib64:$LD_LIBRARY_PATH
export CUDA_VISIBLE_DEVICES=0
export CUDA_DEVICE_ORDER=PCI_BUS_ID
```

## Architecture Impact
This adds a secondary, isolated OpenAI-compatible endpoint on port `8012` for the Qwen4 model, allowing the FastAPI backend to selectively route high-effort agentic tasks to the 35B MoE model while maintaining the 32K context window on the primary 27B model.
