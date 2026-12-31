#!/usr/bin/env bash
# The LoRA sessions on the temporary GPU server: check that LoRA works, score the models, train. Needs a running server: deploy/devbox.sh up && wait
#
#   deploy/lora_test.sh         about 20 min: scores on clean sheets, then the LoRA check
#   deploy/lora_test.sh scans   about 25 min: the 14B and the 4B model on clean sheets and on scans, no LoRA
#   deploy/lora_test.sh train   trains the adapter on the 4B model, scores it, says keep or not.
#                               Try it first with TRAIN_ARGS="--max-steps 20"
#   deploy/lora_test.sh hard    about 30 min: the 14B, the 4B and an adapter you trained, on AI-written sheets.
#                               Needs ADAPTER_DIR=data/lora/results/<run>/adapter
#
# Results go to data/lora/results/ (gitignored).
#
# The server keeps running afterwards. Delete it with: deploy/devbox.sh down
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

WHAT="${1:-lora}"
[[ "$WHAT" =~ ^(lora|scans|train|hard)$ ]] || { echo "usage: deploy/lora_test.sh [lora|scans|train|hard]" >&2; exit 2; }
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
PEFT=peft==0.22.0  # the vLLM image has the rest
# A public adapter for the same base model (Apache-2.0), only for this test.
ADAPTER=ianlee1996/pokerbench-qwen3-14b-lora-mixed
ADAPTER_REV=01b35942318d72ce7fdb504f9d43bba77abd3453
ADAPTER_RANK=32
URL=http://127.0.0.1:8002
if [[ "$WHAT" == hard && ! -f "${ADAPTER_DIR:-}/adapter_model.safetensors" ]]; then
  echo "set ADAPTER_DIR to a folder with adapter_model.safetensors" >&2
  exit 2
fi
QUANT="--quantization awq_marlin"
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
  $IMAGE --model $MODEL --revision $MODEL_REV $QUANT --max-model-len 16384 \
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
if [[ "$WHAT" != lora ]]; then hf $SMALL --revision $SMALL_REV; fi
if [[ "$WHAT" == train || "$WHAT" == hard ]]; then hf $TRAIN --revision $TRAIN_REV; fi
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
  if [[ "$3" == hard_sheets ]]; then file=eval/hard_sheets.jsonl; fi
  uv run python -m eval.run_extract --prompt "$2" --concurrency 8 --data "$file" \
    --out "$OUT/$1-$2-$3.jsonl" --summary "$OUT/$1-$2-$3.summary.json" | tee "$OUT/$1-$2-$3.txt"
}

train() { # leaves the adapter on the server and a copy in $OUT/adapter
  log "train on $TRAIN"
  tar -cz extract/*.py factory data/lora/catalog/{train,val}_mixed.jsonl |
    "$BOX" ssh "rm -rf ~/work && mkdir ~/work && tar -xz -C ~/work"
  # Detached: the training goes on if the connection drops.
  "$BOX" ssh bash -s <<EOF
set -e
sudo docker rm -f vllm train >/dev/null 2>&1 || true
sudo rm -rf ~/hf/catalog
sudo docker run -d --name train --gpus all --ipc=host -v ~/hf:/root/.cache/huggingface -v ~/work:/work -w /work \
  --entrypoint bash $IMAGE -c "uv pip install --system -q $PEFT && python3 -m factory.lora.train --model $TRAIN \
  --revision $TRAIN_REV --rank $TRAIN_RANK --out /root/.cache/huggingface/catalog ${TRAIN_ARGS:-}" >/dev/null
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

serve_adapter() { # label
  serve "$1" --enable-lora --max-loras 1 --max-lora-rank "$TRAIN_RANK" \
    --lora-modules catalog=/root/.cache/huggingface/catalog
}

serve base
if [[ "$WHAT" == hard ]]; then
  score 14b fewshot hard_sheets
  tar -cz -C "$ADAPTER_DIR" . | "$BOX" ssh "sudo rm -rf ~/hf/catalog && sudo mkdir -p ~/hf/catalog && sudo tar -xz -C ~/hf/catalog"
  MODEL="$SMALL" MODEL_REV="$SMALL_REV" LLM_MODEL=catalog
  serve_adapter catalog
  for prompt in short fewshot; do score catalog "$prompt" hard_sheets; done
  LLM_MODEL="$SMALL" # the same server also answers without the adapter
  for prompt in short fewshot; do score 4b "$prompt" hard_sheets; done
  LLM_MODEL=catalog
  uv run python -m eval.check_category --model catalog | tee "$OUT/category-compressed.txt"
  MODEL="$TRAIN" MODEL_REV="$TRAIN_REV" QUANT=""
  serve_adapter full
  uv run python -m eval.check_category --model catalog | tee "$OUT/category-full.txt"
  log "results in $OUT. The server is still running and costs money: deploy/devbox.sh down"
  exit 0
fi
if [[ "$WHAT" == train ]]; then
  for data in test test_scan; do score 14b fewshot "$data"; done
  MODEL="$SMALL" MODEL_REV="$SMALL_REV" LLM_MODEL=catalog
  serve_adapter catalog
  for data in test test_scan; do score catalog short "$data"; done
  uv run python -m eval.keep_rule "$OUT" | tee "$OUT/verdict.txt" || true
  log "results and adapter in $OUT. The server is still running and costs money: deploy/devbox.sh down"
  exit 0
fi
if [[ "$WHAT" == scans ]]; then
  for data in test test_scan; do score 14b fewshot "$data"; done
  MODEL="$SMALL" MODEL_REV="$SMALL_REV" LLM_MODEL="$SMALL"
  serve small
  for prompt in fewshot short; do
    for data in test test_scan; do score 4b "$prompt" "$data"; done
  done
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
