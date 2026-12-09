#!/bin/bash
# usage: bash restart_ctx.sh CTX [KVTYPE]     GPU 0 only
CTX=${1:-131072}; KV=${2:-q8_0}
D=/data/govindu.srimaan/summer-project/agent/backend/llama
SP=/data/govindu.srimaan/summer-project/single-gpu
BIN=$SP/llama.cpp-b13040/build/bin/llama-server
M=$SP/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf
MM=$SP/models/Qwen4-35B-A3B-GGUF/mmproj-BF16.gguf
LOG=$D/server_ctx$CTX.log
eval "$(grep -E '^export ' $D/run_new.sh)"
export CUDA_VISIBLE_DEVICES=0
H=$($BIN --help 2>&1)
EXTRA=()
if echo "$H" | grep -q -- '--cache-type-k'; then EXTRA+=(--cache-type-k "$KV" --cache-type-v "$KV")
else echo "ABORT (nothing stopped): no --cache-type-k"; exit 1; fi
if echo "$H" | grep -E -- '--flash-attn' | grep -q 'on|off'; then EXTRA+=(--flash-attn on)
elif echo "$H" | grep -q -- '--flash-attn'; then EXTRA+=(--flash-attn)
else echo "ABORT (nothing stopped): no --flash-attn"; exit 1; fi
echo "args: ctx=$CTX kv=$KV extra=${EXTRA[*]}"
health() { curl --noproxy '*' -s -m 2 http://127.0.0.1:8012/health | grep -q ok; }
wait_up() { for i in $(seq 1 150); do health && return 0; sleep 2; done; return 1; }
PIDS=$(ss -tlnp 'sport = :8012' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)
[ -n "$PIDS" ] && kill $PIDS
for i in $(seq 1 30); do ss -tln 'sport = :8012' | grep -q 8012 || break; sleep 1; done
if ss -tln 'sport = :8012' | grep -q 8012; then echo "ABORT: port 8012 still busy"; exit 1; fi
nohup $BIN --model "$M" --host 127.0.0.1 --port 8012 -ngl 99 --jinja --mmproj "$MM" \
  --ctx-size "$CTX" --parallel 1 "${EXTRA[@]}" > "$LOG" 2>&1 &
NEW=$!
echo "starting pid $NEW, waiting for health (up to 5 min)..."
if wait_up; then
  echo "UP"
  grep -iE 'kv buffer|kv_cache|compute buffer|n_ctx' "$LOG" | head -8 | cut -c1-160
  nvidia-smi -i 0 --query-gpu=memory.used,memory.total --format=csv
  curl --noproxy '*' -s http://127.0.0.1:8012/props | grep -o '"n_ctx":[0-9]*' | head -1
  curl --noproxy '*' -s http://127.0.0.1:8012/v1/chat/completions -H 'Content-Type: application/json' \
    -d '{"model":"q","messages":[{"role":"user","content":"Count from 1 to 60 separated by spaces."}],"max_tokens":200,"chat_template_kwargs":{"enable_thinking":false}}' \
    | grep -oE '"(predicted_per_second|prompt_per_second)":[0-9.]+'
else
  echo "FAILED, log tail:"; tail -15 "$LOG" | cut -c1-200
  kill $NEW 2>/dev/null; sleep 3
  echo "rolling back to run_new.sh (32k)"
  nohup bash $D/run_new.sh > $D/rollback.log 2>&1 &
  wait_up && echo "ROLLBACK OK (32k)" || echo "ROLLBACK ALSO FAILED, see $D/rollback.log"
fi
