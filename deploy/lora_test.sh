#!/usr/bin/env bash
# The LoRA sessions on the temporary GPU server: check that LoRA works, score the models, train. Needs a running server: deploy/devbox.sh up && wait
#
#   deploy/lora_test.sh         about 20 min: scores on clean sheets, then the LoRA check
#   deploy/lora_test.sh train   about 50 min: trains the adapter on the 4B model, then compares.
#   deploy/lora_test.sh compare about 35 min: only compares. ADAPTER_DIR=data/lora/results/<run>/adapter
#                               14B, 4B and 4B + adapter on the four test sets, then keep or not.
#   deploy/lora_test.sh teach   about 1 h: the 14B writes and answers training sheets, in data/lora/distill.
#                               Look at them, then: TRAIN_DATA=data/lora/distill deploy/lora_test.sh train
#
# Results go to data/lora/results/ (gitignored).
#
# The server keeps running afterwards. Delete it with: deploy/devbox.sh down
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

WHAT="${1:-lora}"
[[ "$WHAT" =~ ^(lora|teach|train|compare)$ ]] || { echo "usage: deploy/lora_test.sh [lora|teach|train|compare]" >&2; exit 2; }
BOX="${DEVBOX:-deploy/devbox.sh}"
IMAGE=vllm/vllm-openai:v0.33.0
MODEL=Qwen/Qwen3-14B-AWQ
MODEL_REV=31c69efc29464b6bb0aee1398b5a7b50a99340c3
# With an adapter, can it do the same work for less?
SMALL=Qwen/Qwen3-4B-AWQ
SMALL_REV=74d4bd2bd4bff9cafc9345221320bffb08b406a3
# Training needs the same model before it was compressed.
TRAIN=Qwen/Qwen3-4B
TRAIN_REV=1cfa9a7208912126459214e8b04321603b3df60c
TRAIN_RANK=16
TRAIN_DATA="${TRAIN_DATA:-data/lora/catalog}"
PEFT=peft==0.22.0  # the vLLM image has the rest
# A public adapter for the same base model (Apache-2.0), only for this test.
ADAPTER=ianlee1996/pokerbench-qwen3-14b-lora-mixed
ADAPTER_REV=01b35942318d72ce7fdb504f9d43bba77abd3453
ADAPTER_RANK=32
URL=http://127.0.0.1:8002
if [[ "$WHAT" == compare && ! -f "${ADAPTER_DIR:-}/adapter_model.safetensors" ]]; then
  echo "set ADAPTER_DIR to a folder with adapter_model.safetensors" >&2
  exit 2
fi
if [[ "$WHAT" == train && "$TRAIN_DATA" != data/lora/catalog && ! -s "$TRAIN_DATA/train_mixed.jsonl" ]]; then
  echo "no training sheets in $TRAIN_DATA: run deploy/lora_test.sh teach first" >&2
  exit 2
fi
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
if [[ "$WHAT" == teach ]]; then uv run python -m factory.lora.real_data; fi
if [[ "$WHAT" != lora ]]; then # on the laptop, while the server downloads
  uv run python -m factory.lora.scans >"$OUT/scans.txt" &
  SCANS=$!
fi
log "download vLLM and the models (several minutes)"
"$BOX" ssh bash -s <<EOF
set -e
mkdir -p ~/hf
sudo docker pull -q $IMAGE
hf() { sudo docker run --rm -v ~/hf:/root/.cache/huggingface --entrypoint hf $IMAGE download "\$@" >/dev/null; }
hf $MODEL --revision $MODEL_REV
if [[ "$WHAT" == train || "$WHAT" == compare ]]; then hf $SMALL --revision $SMALL_REV; fi
if [[ "$WHAT" == train ]]; then hf $TRAIN --revision $TRAIN_REV; fi
if [[ "$WHAT" != lora ]]; then exit; fi
hf $ADAPTER adapter_config.json adapter_model.safetensors --revision $ADAPTER_REV --local-dir /root/.cache/huggingface/test-adapter
EOF
if [[ "$WHAT" != lora ]]; then
  wait "$SCANS"
  cat "$OUT/scans.txt"
fi

setsid "$BOX" tunnel >/dev/null 2>&1 &
TUNNEL=$!
trap 'kill -- -$TUNNEL 2>/dev/null || true' EXIT

score() { # name, prompt, test file
  local file="data/lora/catalog/$3.jsonl"
  if [[ "$3" == hard_* ]]; then file="eval/$3.jsonl"; fi
  uv run python -m eval.run_extract --prompt "$2" --concurrency 8 --data "$file" \
    --out "$OUT/$1-$2-$3.jsonl" --summary "$OUT/$1-$2-$3.summary.json" | tee "$OUT/$1-$2-$3.txt"
}

train() { # leaves the adapter on the server and a copy in $OUT/adapter
  log "train on $TRAIN"
  tar -cz extract/*.py factory "$TRAIN_DATA"/{train,val}_mixed.jsonl |
    "$BOX" ssh "rm -rf ~/work && mkdir ~/work && tar -xz -C ~/work"
  # Detached: the training goes on if the connection drops.
  "$BOX" ssh bash -s <<EOF
set -e
sudo docker rm -f vllm train >/dev/null 2>&1 || true
sudo rm -rf ~/hf/catalog
sudo docker run -d --name train --gpus all --ipc=host -v ~/hf:/root/.cache/huggingface -v ~/work:/work -w /work \
  --entrypoint bash $IMAGE -c "uv pip install --system -q $PEFT && python3 -m factory.lora.train --model $TRAIN \
  --revision $TRAIN_REV --data $TRAIN_DATA --rank $TRAIN_RANK --out /root/.cache/huggingface/catalog ${TRAIN_ARGS:-}" >/dev/null
EOF
  "$BOX" ssh "sudo docker logs -f train 2>&1" | tee "$OUT/train.log"
  if [[ "$("$BOX" ssh "sudo docker wait train")" != 0 ]]; then
    echo "the training failed. Log: $OUT/train.log" >&2
    exit 1
  fi
  mkdir -p "$OUT/adapter"
  "$BOX" ssh "sudo tar -cz -C ~/hf/catalog ." | tar -xz -C "$OUT/adapter"
}

if [[ "$WHAT" == train ]]; then train; fi

serve base
if [[ "$WHAT" == teach ]]; then
  uv run python -m factory.lora.teacher --model "$MODEL" --base-url "$URL/v1" | tee "$OUT/teacher.txt"
  log "training sheets in data/lora/distill. The server is still running and costs money: deploy/devbox.sh down"
  exit 0
fi
if [[ "$WHAT" != lora ]]; then
  sets=(test test_scan hard_sheets hard_sheets_2 hard_sheets_3)
  for data in "${sets[@]}"; do score 14b fewshot "$data"; done
  if [[ "$WHAT" == compare ]]; then
    tar -cz -C "$ADAPTER_DIR" . | "$BOX" ssh "sudo rm -rf ~/hf/catalog && sudo mkdir -p ~/hf/catalog && sudo tar -xz -C ~/hf/catalog"
  fi
  MODEL="$SMALL" MODEL_REV="$SMALL_REV"
  serve catalog --enable-lora --max-loras 1 --max-lora-rank "$TRAIN_RANK" \
    --lora-modules catalog=/root/.cache/huggingface/catalog
  LLM_MODEL="$SMALL" # this server also answers without the adapter
  for data in "${sets[@]}"; do score 4b fewshot "$data"; done
  LLM_MODEL=catalog
  for data in "${sets[@]}"; do score catalog short "$data"; done
  score catalog fewshot hard_sheets_3
  uv run python -m eval.check_category --model catalog | tee "$OUT/category.txt"
  uv run python -m eval.keep_rule "$OUT" | tee "$OUT/verdict.txt" || true
  log "results in $OUT. The server is still running and costs money: deploy/devbox.sh down"
  exit 0
fi

uv run python -m eval.check_lora --save "$OUT/base.json"
for prompt in short fewshot; do score 14b "$prompt" test; done

serve lora --enable-lora --max-loras 2 --max-lora-rank "$ADAPTER_RANK" \
  --lora-modules test=/root/.cache/huggingface/test-adapter
if uv run python -m eval.check_lora --compare "$OUT/base.json" --adapter test | tee "$OUT/verdict.txt"; then
  log "GO: LoRA works on this model"
else
  log "NO-GO: see $OUT/verdict.txt"
fi
log "results in $OUT. The server is still running and costs money: deploy/devbox.sh down"
