"""Does the model say "other" for products that fit no category? The first adapter never did.

uv run python -m eval.check_category --model catalog

Each sheet is asked twice: with the JSON schema forced by the server, and free. Read it like this
- wrong only with the schema: the server blocks the word, so fix the schema or the server.
- wrong in both, also on training sheets: the model did not learn it, so fix the data or the training.
- right on training sheets, wrong on new ones: it learned the products by heart, so add more kinds.
Run it on the compressed and on the full model: right only on the full one means that compression did it.
"""

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

from openai import AsyncOpenAI

from agent.config import get_settings
from extract.prompts import STYLES, build_messages
from extract.schema import OTHER, response_format

SETS = {
    "training sheets": "data/lora/catalog/train_mixed.jsonl",
    "test sheets": "data/lora/catalog/test.jsonl",
    "AI-written": "eval/hard_sheets.jsonl",
    "AI-written 2": "eval/hard_sheets_2.jsonl",
    "real and new": "eval/hard_sheets_3.jsonl",
}
MAX_ROWS = 20


def read_category(text: str) -> str:
    try:
        return str(json.loads(text)["category"])
    except (ValueError, KeyError, TypeError):
        return "not JSON"


async def ask(client: AsyncOpenAI, model: str, prompt: str, sheet: str, schema: bool) -> str:
    r = await client.chat.completions.create(
        model=model,
        messages=build_messages(sheet, prompt),
        temperature=0,
        max_tokens=1024,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        **({"response_format": response_format()} if schema else {}),
    )
    return read_category(r.choices[0].message.content or "")


async def run(client: AsyncOpenAI, model: str, prompt: str, sets: dict[str, str]) -> None:
    gate = asyncio.Semaphore(8)

    async def one(sheet: str, schema: bool) -> str:
        async with gate:
            return await ask(client, model, prompt, sheet, schema)

    print(f"model={model} prompt={prompt}: products that fit no category")
    for name, path in sets.items():
        rows = [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines()]
        rows = [r for r in rows if r["expected"]["category"] == OTHER][:MAX_ROWS]
        for schema in (True, False):
            got = Counter(await asyncio.gather(*(one(r["sheet"], schema) for r in rows)))
            wrong = ", ".join(f"{k} {n}" for k, n in got.most_common() if k != OTHER)
            label = "forced JSON" if schema else "free"
            line = f"  {name:<16}{label:<12} right {got[OTHER]} of {len(rows)}"
            print(line + (f"  wrong: {wrong}" if wrong else ""))


def main(argv: list[str] | None = None) -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base-url", default=s.llm_base_url)
    ap.add_argument("--model", default=s.extract_model or s.llm_model)
    ap.add_argument("--prompt", choices=STYLES, default="short")
    args = ap.parse_args(argv)
    client = AsyncOpenAI(base_url=args.base_url, api_key=s.llm_api_key or "EMPTY", timeout=120)
    asyncio.run(run(client, args.model, args.prompt, SETS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
