#!/usr/bin/env bash
set -u
cd /data/govindu.srimaan/summer-project/single-gpu/llama.cpp-b13040
export CUDA_VISIBLE_DEVICES=0
export LD_LIBRARY_PATH=/data/govindu.srimaan/summer-project/single-gpu/cuda-12.9-unified/lib64:/data/govindu.srimaan/summer-project/single-gpu/cuda-12.9-unified/lib64:/data/govindu.srimaan/summer-project/single-gpu/cuda-12.9-unified/lib64:/usr/local/cuda-13.1/lib64/stubs:/usr/local/cuda-13.1/lib64:
exec /data/govindu.srimaan/summer-project/single-gpu/llama.cpp-b13040/build/bin/llama-server --model /data/govindu.srimaan/summer-project/single-gpu/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf --host 127.0.0.1 --port 8012 -ngl 99 --jinja --mmproj /data/govindu.srimaan/summer-project/single-gpu/models/Qwen4-35B-A3B-GGUF/mmproj-BF16.gguf --ctx-size 32768 --parallel 1
