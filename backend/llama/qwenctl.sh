#!/bin/bash
# qwenctl: start/stop Qwen4 (llama.cpp :8012), Flair API (:8003), Flair UI (:5174). GPU 0 only.
ROOT=/data/govindu.srimaan/summer-project
AG=$ROOT/agent
LD=$AG/backend/llama
SP=$ROOT/single-gpu
BIN=$SP/llama.cpp-b13040/build/bin/llama-server
M=$SP/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf
MM=$SP/models/Qwen4-35B-A3B-GGUF/mmproj-BF16.gguf
PY=$ROOT/vllm-env/bin/python
CTX_DEFAULT=131072; KV_DEFAULT=q8_0

pids() { ss -tlnp "sport = :$1" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u; }
listening() { ss -tln "sport = :$1" 2>/dev/null | grep -q ":$1"; }

stop_port() {
  local p; p=$(pids "$2")
  if [ -z "$p" ]; then echo "$1: not running"; return 0; fi
  kill $p
  for i in $(seq 1 40); do listening "$2" || { echo "$1: stopped"; return 0; }; sleep 1; done
  echo "$1: still listening after 40s (pid $p); not forcing it"; return 1
}

start_llm() {
  local ctx=${1:-$CTX_DEFAULT} kv=${2:-$KV_DEFAULT} log pid
  if listening 8012; then echo "llm: already running (use: restart llm [ctx])"; return 0; fi
  eval "$(grep -E '^export ' $LD/run_new.sh)"
  export CUDA_VISIBLE_DEVICES=0
  log=$LD/server_ctx$ctx.log
  nohup $BIN --model "$M" --host 127.0.0.1 --port 8012 -ngl 99 --jinja --mmproj "$MM" \
    --ctx-size "$ctx" --parallel 1 --cache-type-k $kv --cache-type-v $kv --flash-attn on > "$log" 2>&1 &
  pid=$!
  echo "llm: starting pid $pid ctx=$ctx kv=$kv (log: $log)"
  for i in $(seq 1 150); do
    curl --noproxy '*' -s -m 2 http://127.0.0.1:8012/health | grep -q ok && { echo "llm: UP"; return 0; }
    kill -0 $pid 2>/dev/null || { echo "llm: process died, log tail:"; tail -12 "$log" | cut -c1-180; return 1; }
    sleep 2
  done
  echo "llm: not healthy after 5 min, see $log"; return 1
}

start_api() {
  if listening 8003; then echo "api: already running"; return 0; fi
  cd $AG/backend || return 1
  nohup $PY -m uvicorn main:app --host 0.0.0.0 --port 8003 > /tmp/backend.log 2>&1 &
  sleep 4
  if listening 8003; then echo "api: UP (:8003)"; else echo "api: failed, log tail:"; tail -10 /tmp/backend.log | cut -c1-180; return 1; fi
}

start_ui() {
  if listening 5174; then echo "ui: already running"; return 0; fi
  cd $AG/frontend || return 1
  nohup ./node_modules/.bin/vite --config vite.flair.config.js --host 0.0.0.0 --port 5174 --strictPort > /tmp/vite.log 2>&1 &
  sleep 4
  if listening 5174; then echo "ui: UP (:5174)"; else echo "ui: failed, log tail:"; tail -10 /tmp/vite.log | cut -c1-180; return 1; fi
}

status() {
  local x
  for x in "llm 8012" "api 8003" "ui 5174"; do
    set -- $x
    if listening "$2"; then echo "$1 :$2  UP   pid $(pids "$2" | tr '\n' ' ')"; else echo "$1 :$2  down"; fi
  done
  if listening 8012; then
    curl --noproxy '*' -s -m 3 http://127.0.0.1:8012/props | grep -o '"n_ctx":[0-9]*' | head -1
  fi
  echo -n "GPU0 memory: "; nvidia-smi -i 0 --query-gpu=memory.used,memory.total --format=csv,noheader
}

usage() { echo "usage: qwenctl {status|start|stop|restart|logs} [llm|api|ui|all] [ctx] [kvtype]   (default target: all, ctx 131072, kv q8_0)"; }

cmd=${1:-status}; tgt=${2:-all}; ctx=${3:-$CTX_DEFAULT}; kv=${4:-$KV_DEFAULT}
case "$cmd" in
  status) status ;;
  start)
    case "$tgt" in
      llm) start_llm "$ctx" "$kv" ;;
      api) start_api ;;
      ui)  start_ui ;;
      all) start_llm "$ctx" "$kv" && start_api && start_ui ;;
      *) usage ;;
    esac ;;
  stop)
    case "$tgt" in
      llm) stop_port llm 8012 ;;
      api) stop_port api 8003 ;;
      ui)  stop_port ui 5174 ;;
      all) stop_port ui 5174; stop_port api 8003; stop_port llm 8012 ;;
      *) usage ;;
    esac ;;
  restart) bash "$0" stop "$tgt"; bash "$0" start "$tgt" "$ctx" "$kv" ;;
  logs) tail -n 25 "$LD/server_ctx$CTX_DEFAULT.log" /tmp/backend.log /tmp/vite.log 2>/dev/null | cut -c1-180 ;;
  *) usage ;;
esac
