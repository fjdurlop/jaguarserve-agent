"""Does LoRA really work on the served model? Two steps, against the same server address.

uv run python -m eval.check_lora --save base.json                       # server without LoRA
uv run python -m eval.check_lora --compare base.json --adapter test     # server with LoRA

Passes when the adapter is listed, changes the answers, and leaves the base model as it was. Answers can
differ a little between two runs of the same model, so that difference is measured and not ignored.
"""

import argparse
import json
import sys
from pathlib import Path

from openai import OpenAI

from agent.config import get_settings

PROMPTS = (
    "Explain in two sentences what an ultrasound machine does.",
    "¿Qué diferencia hay entre un monitor de pacientes y un ventilador?",
    "Write three short tips to keep a centrifuge clean.",
    "Return a JSON object with the keys name and weight for a 4.8 kg device called Alto 1.",
    "You hold a pair of aces before the flop and a player raises. Fold, call or raise? Answer in one line.",
)
MIN_SAME = 4  # of 5: one late difference in a long answer is rounding, not another model


def answers(client: OpenAI, model: str) -> list[str]:
    out = []
    for p in PROMPTS:
        r = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": p}],
            temperature=0,
            max_tokens=80,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        out.append(r.choices[0].message.content or "")
    return out


def same(a: list[str], b: list[str]) -> int:
    return sum(x == y for x, y in zip(a, b, strict=True))


def verdict(
    before: list[str], base: list[str], again: list[str], adapter: list[str]
) -> list[tuple[bool, str]]:
    n = len(before)
    noise = n - same(base, again)
    changed = n - same(base, adapter)
    return [
        (all(a.strip() for a in adapter), "the adapter answers every prompt"),
        (
            changed > noise,
            f"the adapter changes {changed} of {n} answers (repeating the base changes {noise})",
        ),
        (
            same(before, base) >= MIN_SAME,
            f"the base gives {same(before, base)} of {n} answers as without LoRA",
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base-url", default=s.llm_base_url)
    ap.add_argument("--model", default=s.llm_model)
    ap.add_argument("--adapter", default="test")
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--save", type=Path)
    what.add_argument("--compare", type=Path)
    args = ap.parse_args(argv)
    client = OpenAI(base_url=args.base_url, api_key=s.llm_api_key, timeout=120)

    if args.save:
        args.save.write_text(json.dumps(answers(client, args.model), ensure_ascii=False), encoding="utf-8")
        print(f"saved {len(PROMPTS)} answers of {args.model}")
        return 0

    listed = {m.id for m in client.models.list()}
    if not {args.model, args.adapter} <= listed:
        print(f"FAIL the server lists {sorted(listed)}, expected {args.model} and {args.adapter}")
        return 1
    print("ok   the server lists the base model and the adapter")
    before = json.loads(args.compare.read_text(encoding="utf-8"))
    base, again = answers(client, args.model), answers(client, args.model)
    results = verdict(before, base, again, answers(client, args.adapter))
    for ok, text in results:
        print(f"{'ok  ' if ok else 'FAIL'} {text}")
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
