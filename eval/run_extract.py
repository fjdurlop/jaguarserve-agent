"""Score a served model on the synthetic supplier sheets.

uv run python -m factory.lora.catalog_data                 # once, writes data/lora/catalog
uv run python -m eval.run_extract --prompt short
uv run python -m eval.run_extract --prompt fewshot --out fewshot.jsonl
uv run python -m eval.run_extract --prompt short --model catalog
uv run python -m eval.run_extract --prompt fewshot --data data/lora/catalog/test_scan.jsonl   # OCR text
uv run python -m eval.run_extract --prompt fewshot --data eval/hard_sheets.jsonl   # AI-written
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from agent.config import get_settings
from extract.client import Extractor, Result, ServerError, extract_many
from extract.prompts import STYLES
from extract.schema import OTHER
from extract.score import Score, score_one
from factory.lora.catalog_data import UNSEEN_LAYOUTS


def summarize(rows: list[dict], results: list[Result]) -> dict[str, dict]:
    groups = {
        "all": Score(),
        "seen layouts": Score(),
        "unseen layouts": Score(),
        "en": Score(),
        "es": Score(),
        "no category": Score(),  # products that fit none: the answer must be "other"
        "light scan": Score(),
        "medium scan": Score(),
        "heavy scan": Score(),
        "clear enough": Score(),  # scans that extract would not send to a person
    }
    for row, res in zip(rows, results, strict=True):
        s = score_one(res.product, row["expected"], row["accept"])
        layout = "unseen layouts" if row["layout"] in UNSEEN_LAYOUTS else "seen layouts"
        names = ["all", row["lang"]] + [layout] * (row["layout"] != "ai")
        names += ["no category"] * (row["expected"]["category"] == OTHER)
        if "scan" in row:
            names += [f"{row['scan']} scan"] + ["clear enough"] * (not row["doubt"])
        for name in names:
            groups[name].add(s)
    return {k: v.as_dict() for k, v in groups.items() if v.records}


async def run(args: argparse.Namespace, rows: list[dict]) -> tuple[list[Result], float]:
    s = get_settings()
    ex = Extractor(args.base_url, args.model, args.prompt, s.llm_api_key, s.extract_timeout)
    t0 = time.perf_counter()
    try:
        results = await extract_many(ex.extract, [(r["id"], r["sheet"]) for r in rows], args.concurrency)
    finally:
        await ex.close()
    return results, time.perf_counter() - t0


def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--data", type=Path, default=Path("data/lora/catalog/test.jsonl"))
    ap.add_argument("--base-url", default=s.llm_base_url)
    ap.add_argument("--model", default=s.extract_model or s.llm_model)
    ap.add_argument("--prompt", choices=STYLES, default=s.extract_prompt)
    ap.add_argument("--concurrency", type=int, default=s.extract_concurrency)
    ap.add_argument("--out", type=Path, help="write every answer as JSONL")
    ap.add_argument("--summary", type=Path, help="write the scores as JSON, for eval.keep_rule")
    args = ap.parse_args()
    rows = [json.loads(ln) for ln in args.data.read_text(encoding="utf-8").splitlines() if ln.strip()]
    try:
        results, seconds = asyncio.run(run(args, rows))
    except ServerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"model={args.model} prompt={args.prompt} concurrency={args.concurrency}")
    print(f"{'group':<16}{'records':>8}{'valid %':>9}{'fields %':>10}{'invented %':>12}{'summary %':>11}")
    groups = summarize(rows, results)
    for name, g in groups.items():
        print(
            f"{name:<16}{g['records']:>8}{g['valid_json']:>9}{g['field_score']:>10}"
            f"{g['invented']:>12}{g['summary_f1']:>11}"
        )
    print(f"sheets/s {len(rows) / seconds:.2f}")
    if args.summary:
        speed = {"model": args.model, "prompt": args.prompt, "sheets_per_s": len(rows) / seconds}
        args.summary.write_text(json.dumps(speed | {"groups": groups}, indent=2), encoding="utf-8")
    if args.out:
        lines = (
            json.dumps({"id": r.id, "error": r.error, "raw": r.raw}, ensure_ascii=False) for r in results
        )
        args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
