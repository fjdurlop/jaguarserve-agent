#!/usr/bin/env bash
# Go or no-go: does LoRA work on the AWQ model we serve? Also scores the base model on the test sheets,
# which is the score a trained adapter has to beat. Needs a running server: deploy/devbox.sh up && wait
#
#   deploy/lora_test.sh     about 45 min, results in data/lora/results/ (gitignored)
#
# The server keeps running afterwards. Delete it with: deploy/devbox.sh down
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

BOX="${DEVBOX:-deploy/devbox.sh}"
IMAGE=vllm/vllm-openai:v0.33.0
MODEL=Qwen/Qwen3-14B-AWQ
MODEL_REV=31c69efc29464b6bb0aee1398b5a7b50a99340c3
# A public adapter for the same base model (Apache-2.0), only for this test.
ADAPTER=ianlee1996/pokerbench-qwen3-14b-lora-mixed
ADAPTER_REV=01b35942318d72ce7fdb504f9d43bba77abd3453
ADAPTER_RANK=32
URL=http://127.0.0.1:8002
OUT="data/lora/results/$(date -u +%Y%m%d-%H%M)"
export LLM_BASE_URL="$URL/v1" LLM_MODEL="$MODEL" LLM_API_KEY=EMPTY

log() { printf '\033[1m==> %s\033[0m\n' "$*"; }

serve() { # label, extra vLLM arguments
  local label="$1"
  shift
  log "start vLLM: $label"
  "$BOX" ssh bash -s <<EOF
set -e
sudo docker rm -f vllm >/dev/null 2>&1 || true
sudo docker run -d --name vllm --gpus all --ipc=host -p 127.0.0.1:8002:8000 -v ~/hf:/root/.cache/huggingface \
  $IMAGE --model $MODEL --revision $MODEL_REV --quantization awq_marlin --max-model-len 16384 \
  --gpu-memory-utilization 0.90 --enable-prefix-caching $* >/dev/null
EOF
  for _ in $(seq 120); do
    if curl -fsS -m 5 "$URL/health" >/dev/null 2>&1; then
      "$BOX" ssh "sudo docker logs vllm 2>&1" >"$OUT/vllm-$label.log"
      grep -iE "KV cache size|maximum concurrency|loading took" "$OUT/vllm-$label.log" || true
      return
    fi
    if [[ "$("$BOX" ssh "sudo docker inspect -f '{{.State.Running}}' vllm")" == false ]]; then
      "$BOX" ssh "sudo docker logs vllm 2>&1" >"$OUT/vllm-$label.log"
      tail -30 "$OUT/vllm-$label.log"
      echo "NO-GO: vLLM stopped while starting ($label). Full log: $OUT/vllm-$label.log" >&2
      exit 1
    fi
    sleep 10
  done
  echo "vLLM is not ready after 20 minutes" >&2
  exit 1
}

if curl -s -m 2 -o /dev/null "$URL"; then
  echo "something already answers on $URL: stop it first, or the wrong server is tested" >&2
  exit 1
fi
mkdir -p "$OUT"
uv run python -m factory.lora.catalog_data >/dev/null
log "download vLLM, the model and the test adapter (several minutes)"
"$BOX" ssh bash -s <<EOF
set -e
mkdir -p ~/hf
sudo docker pull -q $IMAGE
hf() { sudo docker run --rm -v ~/hf:/root/.cache/huggingface --entrypoint hf $IMAGE download "\$@" >/dev/null; }
hf $MODEL --revision $MODEL_REV
hf $ADAPTER adapter_config.json adapter_model.safetensors --revision $ADAPTER_REV --local-dir /root/.cache/huggingface/test-adapter
EOF

setsid "$BOX" tunnel >/dev/null 2>&1 &
TUNNEL=$!
trap 'kill -- -$TUNNEL 2>/dev/null || true' EXIT

serve base
uv run python -m eval.check_lora --save "$OUT/base.json"
for prompt in short fewshot; do
  uv run python -m eval.run_extract --prompt "$prompt" --concurrency 8 --out "$OUT/$prompt.jsonl" | tee "$OUT/$prompt.txt"
done

serve lora --enable-lora --max-loras 2 --max-lora-rank "$ADAPTER_RANK" \
  --lora-modules test=/root/.cache/huggingface/test-adapter
if uv run python -m eval.check_lora --compare "$OUT/base.json" --adapter test | tee "$OUT/verdict.txt"; then
  log "GO: LoRA works on this model"
else
  log "NO-GO: see $OUT/verdict.txt"
fi
log "results in $OUT. The server is still running and costs money: deploy/devbox.sh down"
