"""Train the `catalog` LoRA adapter: messy sheet in, product JSON out.

Runs on the GPU server inside the vLLM image, which has torch and transformers, plus `peft`.
deploy/lora_test.sh train does it all. By hand:

python -m factory.lora.train --model Qwen/Qwen3-4B --data data/lora/catalog --out adapter

- The prompt is the `short` one, built by the same code that calls the served model.
- Only the answer is learned: the prompt tokens do not count in the loss.
- After each epoch it also counts the right categories: one wrong word hardly moves the average loss.
- The adapter with the lowest validation loss is kept, not the last one.
"""

import argparse
import json
import math
import random
import time
from pathlib import Path

from extract.prompts import build_messages

SEED = 7
IGNORE = -100  # the loss skips these positions
PIECE_TOKENS = 3000  # sheets times longest sheet. 8 x 434 used almost all of a 24 GB GPU
LAYERS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


def encode(tokenizer, row: dict, max_tokens: int = 4096) -> dict:
    """Token ids of prompt + answer, with the prompt hidden from the loss."""
    prompt = tokenizer.apply_chat_template(
        build_messages(row["sheet"], "short"),
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    answer = json.dumps(row["expected"], ensure_ascii=False) + "<|im_end|>"
    p = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    a = tokenizer(answer, add_special_tokens=False)["input_ids"]
    if len(p) + len(a) > max_tokens:  # cutting it would teach half an answer
        raise ValueError(f"{row['id']}: {len(p) + len(a)} tokens, more than {max_tokens}")
    before, after = answer.split('"category": "', 1)
    start = len(tokenizer(before + '"category": "', add_special_tokens=False)["input_ids"])
    end = start + len(tokenizer(after.split('"', 1)[0], add_special_tokens=False)["input_ids"])
    return {"input_ids": p + a, "labels": [IGNORE] * len(p) + a, "category": (len(p) + start, len(p) + end)}


def collate(rows: list[dict], pad: int, device):
    import torch

    size = max(len(r["input_ids"]) for r in rows)
    ids = [r["input_ids"] + [pad] * (size - len(r["input_ids"])) for r in rows]
    labels = [r["labels"] + [IGNORE] * (size - len(r["labels"])) for r in rows]
    mask = [[1] * len(r["input_ids"]) + [0] * (size - len(r["input_ids"])) for r in rows]
    data = {"input_ids": ids, "labels": labels, "attention_mask": mask}
    return {k: torch.tensor(v, device=device) for k, v in data.items()}


def pieces(rows: list[dict], budget: int = PIECE_TOKENS) -> list[list[dict]]:
    """Cut a batch into parts that fit in the GPU. Sheets of similar length go together."""
    out: list[list[dict]] = []
    for row in sorted(rows, key=lambda r: -len(r["input_ids"])):
        if out and len(out[-1][0]["input_ids"]) * (len(out[-1]) + 1) <= budget:
            out[-1].append(row)
        else:
            out.append([row])
    return out


def answer_tokens(rows: list[dict]) -> int:
    return sum(x != IGNORE for r in rows for x in r["labels"][1:])


def batches(rows: list[dict], size: int, rng: random.Random, longest_first: bool = False) -> list[list[dict]]:
    """Random batches. `longest_first`: if the GPU is too small, fail on step 1 and not after an hour."""
    rows = rng.sample(rows, len(rows))
    if longest_first:
        top = sorted(rows, key=lambda r: -len(r["input_ids"]))[:size]
        rows = top + [r for r in rows if not any(r is t for t in top)]
    return [rows[i : i + size] for i in range(0, len(rows), size)]


def rate(step: int, steps: int, top: float) -> float:
    """Learning rate: up during the first 5 % of the steps, then down to zero along a cosine."""
    warm = max(1, steps // 20)
    if step < warm:
        return top * (step + 1) / warm
    return top * 0.5 * (1 + math.cos(math.pi * (step - warm) / max(1, steps - warm)))


def validate(model, rows, size, pad, autocast) -> tuple[float, float]:
    """(mean loss per answer token, share of rows where the model would write the right category)."""
    import torch

    model.eval()
    total = count = right = 0
    with torch.no_grad(), autocast():
        parts = [p for i in range(0, len(rows), size) for p in pieces(rows[i : i + size])]
        for part in parts:
            batch = collate(part, pad, model.device)
            n = int((batch["labels"][:, 1:] != IGNORE).sum())
            out = model(**batch)
            total += out.loss.item() * n
            count += n
            for k, row in enumerate(part):
                start, end = row["category"]
                best = out.logits[k, start - 1 : end - 1].argmax(-1)
                right += best.tolist() == row["input_ids"][start:end]
    model.train()
    return total / count, right / len(rows)


def train(model, train_rows, val_rows, pad: int, out: Path, args) -> dict:
    import torch
    from peft import LoraConfig, get_peft_model

    torch.manual_seed(SEED)
    rng = random.Random(SEED)
    cuda = next(model.parameters()).is_cuda

    def autocast():
        return torch.autocast("cuda", dtype=torch.bfloat16, enabled=cuda)

    model.config.use_cache = False
    model.gradient_checkpointing_enable()  # less memory, about a third slower
    model.enable_input_require_grads()
    lora = LoraConfig(
        r=args.rank, lora_alpha=2 * args.rank, lora_dropout=0.05, target_modules=LAYERS, task_type="CAUSAL_LM"
    )
    model = get_peft_model(model, lora)
    model.print_trainable_parameters()
    weights = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(weights, lr=args.lr, weight_decay=0.0)
    steps = args.epochs * math.ceil(len(train_rows) / args.batch)
    steps = min(steps, args.max_steps or steps)

    history = []
    best, step, start = math.inf, 0, time.time()

    def check() -> float:
        loss, categories = validate(model, val_rows, args.batch, pad, autocast)
        history.append({"step": step, "val_loss": loss, "val_category": categories})
        print(
            f"step {step}/{steps} val_loss {loss:.4f}, categories right {100 * categories:.0f} %", flush=True
        )
        return loss

    check()
    model.train()
    for epoch in range(args.epochs):
        for rows in batches(train_rows, args.batch, rng, longest_first=epoch == 0):
            if step == steps:
                break
            for group in optimizer.param_groups:
                group["lr"] = rate(step, steps, args.lr)
            total, loss = answer_tokens(rows), 0.0
            for part in pieces(rows):  # each part counts by its answer tokens, as in one big batch
                with autocast():
                    share = model(**collate(part, pad, model.device)).loss * answer_tokens(part) / total
                share.backward()
                loss += share.item()
            if not math.isfinite(loss):
                raise RuntimeError(f"the loss is {loss} at step {step}")
            torch.nn.utils.clip_grad_norm_(weights, 1.0)
            optimizer.step()
            optimizer.zero_grad(set_to_none=True)
            step += 1
            if step % 10 == 0:
                minutes = (time.time() - start) / 60
                left = minutes / step * (steps - step)
                print(f"step {step}/{steps} loss {loss:.4f}, about {left:.0f} min left", flush=True)
        val = check()
        if val < best:
            best = val
            model.save_pretrained(out)
            print("  kept", flush=True)
        if step == steps:
            break
    gb = torch.cuda.max_memory_allocated() / 2**30 if cuda else 0
    return {
        "best_val_loss": best,
        "history": history,
        "gpu_gb": round(gb, 1),
        "minutes": (time.time() - start) / 60,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--revision")
    ap.add_argument("--data", type=Path, default=Path("data/lora/catalog"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--max-steps", type=int, default=0, help="stop early, to try it out")
    args = ap.parse_args()

    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.model, revision=args.revision)

    def load(split):
        text = (args.data / f"{split}_mixed.jsonl").read_text(encoding="utf-8")
        return [encode(tokenizer, json.loads(ln)) for ln in text.splitlines()]

    rows, val = load("train"), load("val")
    print(f"train {len(rows)}, val {len(val)}, longest {max(len(r['input_ids']) for r in rows + val)} tokens")
    cuda = torch.cuda.is_available()  # the CPU is only for trying the script on a tiny model
    dtype = torch.bfloat16 if cuda else torch.float32
    model = AutoModelForCausalLM.from_pretrained(args.model, revision=args.revision, dtype=dtype)
    model.to("cuda" if cuda else "cpu")
    report = train(model, rows, val, tokenizer.pad_token_id, args.out, args)
    report |= {
        "base": args.model,
        "revision": args.revision,
        "seed": SEED,
        "train": len(rows),
        "val": len(val),
    }
    report |= {k: getattr(args, k) for k in ("rank", "lr", "epochs", "batch", "max_steps")}
    (args.out / "training.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"saved {args.out}: val_loss {report['best_val_loss']:.4f}, {report['minutes']:.0f} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
