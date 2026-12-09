#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"
PID=$(ss -tlnp 'sport = :8012' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u | head -1)
if [ -n "${PID:-}" ]; then kill "$PID" 2>/dev/null; fi
for i in $(seq 1 30); do ss -tln 'sport = :8012' | grep -q LISTEN || break; sleep 1; done
if ss -tln 'sport = :8012' | grep -q LISTEN; then
  PID=$(ss -tlnp 'sport = :8012' | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u | head -1)
  kill -9 "$PID" 2>/dev/null; sleep 2
fi
nohup bash run_new.sh > /tmp/llama.log 2>&1 &
echo "starting — waiting up to 120s for model + props"
ok=0
for i in $(seq 1 120); do
  if curl -s --noproxy '*' --max-time 2 http://127.0.0.1:8012/props -o /tmp/_props.json 2>/dev/null; then
    if python3 -c 'import json,sys; j=json.load(open("/tmp/_props.json")); sys.exit(0 if j.get("modalities") is not None else 1)' 2>/dev/null; then
      ok=1; break
    fi
  fi
  sleep 1
done
if [ "$ok" = 1 ]; then
  python3 - <<'PY'
import json
j = json.load(open('/tmp/_props.json'))
print('modalities:', j.get('modalities'))
print('slots     :', j.get('total_slots'))
print('n_ctx     :', (j.get('default_generation_settings') or {}).get('n_ctx'))
PY
else
  echo "!! server did not come up with props in 120s"
  echo "!! rollback:  cd $(pwd) && nohup bash run_old.sh > /tmp/llama.log 2>&1 &"
fi
echo "--- /tmp/llama.log (tail)"
tail -n 6 /tmp/llama.log
