"""The big model makes training data for the small one.

uv run python -m factory.lora.catalog_data && uv run python -m factory.lora.scans
uv run python -m factory.lora.real_data
uv run python -m factory.lora.teacher --write 2200   # needs vLLM with the big model; writes data/lora/distill

1. It writes supplier sheets about many kinds of products, in many styles, in English and Spanish.
2. It answers those sheets and the real texts, with the long prompt, twice.
3. An answer is kept only if both agree and every name, code and number is really in the sheet.
4. Answers are cleaned: short summaries, no open values. Half of the written sheets get a product code.
5. Some generated sheets are mixed in: their answers are always right, and they include scans.

`--reuse` does steps 4 and 5 again from kept.jsonl, without the server.
"""

import argparse
import asyncio
import html
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from openai import AsyncOpenAI

from agent.config import get_settings
from agent.llm import strip_think
from extract.client import Extractor, Result, extract_many
from extract.prompts import build_messages
from extract.schema import OTHER, ProductSheet, response_format
from extract.score import norm_text, norm_value
from factory.lora.catalog_terms import KINDS

VAL_SHARE = 0.08
KNOWN_KIND_SHARE = 0.5  # half of the written sheets are about the 20 catalog categories
MIN_AGREE = 0.8  # share of the specs that both answers must have
LANGUAGES = {"en": "English", "es": "Spanish as used in Mexico or Spain"}
STYLES = (
    "a messy note typed by a salesperson, with abbreviations and no labels",
    "a product flyer: short lines, no labels for the maker or the code",
    "a polite e-mail in full sentences",
    "a table pasted from Excel, with broken separators",
    "a catalog entry with one dense paragraph full of numbers",
    "a list of label and value pairs with unusual label names",
    "a quote with price, delivery time and taxes around the product data",
    "a web shop page: title, selling points, then technical data",
    "a chat message with two or three lines",
    "a datasheet with sections such as Performance, Physical and Electrical",
    "text in capital letters with units stuck to the numbers",
    "an importer's sheet with some words in another language",
)
TWISTS = (
    "Put the product name in the middle of the text, not at the start.",
    "Do not give a product code.",
    "Do not name the manufacturer.",
    "Mention an accessory that is sold separately.",
    "Give some values as ranges.",
    "Include one value that is still to be confirmed.",
    "Use technical data that only this kind of product has.",
    "Include dimensions with three numbers.",
    "Add a sentence that describes the product.",
    "Give a limit with words such as 'up to' or 'less than'.",
)
WRITE = (
    "Write one supplier sheet for a medical product, as a real company would send it.\n"
    "Kind of product: {kind}\nLanguage: {language}\nForm: {style}\nDetails: {twists}\n"
    "Invent the brand, the model and the maker; do not use real companies. Brand and maker start with "
    "the letters {letters}. Include {specs} technical values.\nReturn only the text of the sheet."
)


def requests(count: int, kinds: list[str], rng: random.Random) -> list[dict]:
    """What to ask for. The choices are random here, because a model left alone repeats itself."""
    out = []
    for i in range(count):
        lang = rng.choice(list(LANGUAGES))
        known = rng.random() < KNOWN_KIND_SHARE
        kind = rng.choice(rng.choice(KINDS).nouns_en) if known else rng.choice(kinds)
        letters = " and ".join("".join(rng.choices("ABCDEFGHIKLMNOPRSTUVZ", k=1)) for _ in range(2))
        prompt = WRITE.format(
            kind=kind,
            language=LANGUAGES[lang],
            style=rng.choice(STYLES),
            twists=" ".join(rng.sample(TWISTS, rng.randint(1, 3))),
            letters=letters,
            specs=rng.randint(2, 9),
        )
        out.append({"id": f"written-{i:04d}", "lang": lang, "layout": "written", "prompt": prompt})
    return out


def _numbers(text: str) -> list[str]:
    """'1,500' and '1500' are the same number, and so are '4,8' and '4.8'."""
    text = re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", text)
    return [n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)]


def problem(answer: ProductSheet, sheet: str, known: dict | None = None) -> str | None:
    """Why this answer must not be learned. Real texts (known) may have no product name."""
    text = f" {norm_text(sheet)} "
    if not answer.name and not known:
        return "no name"
    for field in ("name", "sku", "manufacturer"):
        value = getattr(answer, field)
        if value and f" {norm_text(value)} " not in text:
            return f"{field} is not in the sheet"
    if not answer.specs:
        return "no specs"
    names = [norm_text(s.name) for s in answer.specs]
    if len(set(names)) != len(names):
        return "the same spec twice"
    found = set(_numbers(sheet))
    if any(n not in found for s in answer.specs for n in _numbers(s.value)):
        return "a number is not in the sheet"
    return None


def agree(a: ProductSheet, b: ProductSheet) -> bool:
    if any(norm_text(getattr(a, f)) != norm_text(getattr(b, f)) for f in ("name", "sku", "manufacturer")):
        return False
    first, second = ({norm_value(s.value) for s in x.specs} for x in (a, b))
    same = len(first & second) / max(1, len(first | second))
    return a.category == b.category and same >= MIN_AGREE


def correct_known(answer: ProductSheet, known: dict) -> ProductSheet:
    """Real texts come with the true maker and code: they win over the model."""
    return answer.model_copy(update=known)


def choose(rows: list[dict], first: list[Result], second: list[Result]) -> tuple[list[dict], Counter]:
    kept, why, seen = [], Counter(), set()
    for row, a, b in zip(rows, first, second, strict=True):
        if a.product is None or b.product is None:
            why["no valid answer"] += 1
            continue
        known = row.get("known", {})
        answer, other = correct_known(a.product, known), correct_known(b.product, known)
        reason = problem(answer, row["sheet"], known) or (
            None if agree(answer, other) else "two different answers"
        )
        key = norm_text(row["sheet"])
        if reason is None and key in seen:
            reason = "same sheet twice"
        if reason:
            why[reason] += 1
            continue
        seen.add(key)
        keep = {k: row[k] for k in ("id", "lang", "layout", "sheet")}
        kept.append(keep | {"expected": answer.model_dump(), "accept": {}})
    return kept, why


OPEN = re.compile(
    r"pending|confirm|\btb[dc]\b|\bconf\.|on request|to be defined|not specified|\bn/?a\b", re.I
)
CODE_LINES = {
    "en": (
        "Ref. {}",
        "Code: {}",
        "P/N {}",
        "SKU {}",
        "Item no. {}",
        "{}",
        "({})",
        "Cat. {}",
        "Order code {}",
    ),
    "es": (
        "Ref. {}",
        "Código: {}",
        "No. de parte {}",
        "SKU {}",
        "Clave {}",
        "{}",
        "({})",
        "Cód. {}",
        "Art. {}",
    ),
}


def new_code(rng: random.Random, maker: str) -> str:
    a = re.sub(r"[^A-Z]", "", maker.upper())[:3] or "AR"
    b = "".join(rng.choices("ABCDEFGHJKLMNPRSTVXZ", k=rng.randint(1, 3)))
    n = rng.randint(10, 99999)
    return rng.choice(
        (f"{a}-{n}", f"{a}{n}", f"{n}-{b}", f"{a}.{n}.{b}", f"{n}", f"{a}-{b}-{n}", f"{b}{n}/{a[0]}")
    )


def polish(row: dict) -> dict | None:
    """Exact fixes for habits of the big model. None when the answer should not be learned at all."""
    rng = random.Random(row["id"])
    sheet, answer = html.unescape(row["sheet"]), dict(row["expected"])
    for field in ("name", "sku", "manufacturer"):
        answer[field] = html.unescape(answer[field]) if answer[field] else None
    specs = []
    for s in answer["specs"]:
        name = re.sub(r"\s*\([^)]*\)", "", html.unescape(s["name"])).strip()
        value = html.unescape(s["value"]).strip()
        if OPEN.search(value) or OPEN.search(s["name"]):
            continue
        if not name or len(value) > 80:
            return None
        specs.append({"name": name, "value": value})
    if not specs:
        return None
    answer["specs"] = specs
    if answer["summary"]:  # the first sentence: long ones repeat the specs and make the small model slow
        first = re.split(r"(?<=[a-z)][.!?])\s+(?=[A-Z])", answer["summary"].strip())[0]
        answer["summary"] = first if len(first) <= 220 else None
    if row["layout"] == "written" and not answer["sku"] and rng.random() < 0.55:
        code = new_code(rng, answer["manufacturer"] or answer["name"])
        line = rng.choice(CODE_LINES[row["lang"]]).format(code)
        lines = sheet.splitlines()
        lines.insert(rng.choice((0, 1, 1, 2, len(lines), len(lines))), line)
        sheet, answer["sku"] = "\n".join(lines), code
    return row | {"sheet": sheet, "expected": answer}


async def write_sheets(client: AsyncOpenAI, model: str, asked: list[dict], concurrency: int) -> list[dict]:
    gate = asyncio.Semaphore(concurrency)

    async def one(i: int, row: dict) -> dict | None:
        async with gate:
            r = await client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": row["prompt"]}],
                temperature=0.9,
                top_p=0.95,
                seed=i,
                max_tokens=700,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
        text = strip_think(r.choices[0].message.content or "").replace("**", "").strip().strip("`").strip()
        if r.choices[0].finish_reason != "stop" or len(text) < 40:
            return None
        return {k: row[k] for k in ("id", "lang", "layout")} | {"sheet": text}

    rows = await asyncio.gather(*(one(i, r) for i, r in enumerate(asked)))
    return [r for r in rows if r]


async def answers(s, model: str, base_url: str, rows: list[dict], concurrency: int) -> list[dict]:
    first = Extractor(base_url, model, "fewshot", api_key=s.llm_api_key, timeout=180)
    client = first.client

    async def again(sheet_id: str, text: str) -> Result:
        """The second answer: some randomness, so that guesses come out different."""
        r = await client.chat.completions.create(
            model=model,
            messages=build_messages(text, "fewshot"),
            response_format=response_format(),
            temperature=0.7,
            seed=1,
            max_tokens=1024,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        raw = strip_think(r.choices[0].message.content or "")
        try:
            return Result(sheet_id, product=ProductSheet.model_validate_json(raw), raw=raw)
        except ValueError:
            return Result(sheet_id, error="not valid", raw=raw)

    sheets = [(r["id"], r["sheet"]) for r in rows]
    a = await extract_many(first.extract, sheets, concurrency)
    b = await extract_many(again, sheets, concurrency)
    await first.close()
    kept, why = choose(rows, a, b)
    print(f"answers: {len(rows)} sheets, {len(kept)} kept. Left out: {dict(why.most_common())}", flush=True)
    return kept


def load(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]


def save(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def mix(args, kept: list[dict]) -> int:
    """Writes train_mixed.jsonl and val_mixed.jsonl."""
    rng = random.Random(7)
    before = len(kept)
    kept = [r for r in map(polish, kept) if r]
    print(f"cleaned: {before} answers, {len(kept)} left")
    if len(kept) < args.min_kept:
        print(f"only {len(kept)} answers are good enough, {args.min_kept} needed", file=sys.stderr)
        return 1
    rng.shuffle(kept)
    cut = round(len(kept) * VAL_SHARE)
    generated = {k: load(args.generated / f"{k}_mixed.jsonl") for k in ("train", "val")}
    for split, rows, extra in (("val", kept[:cut], cut // 4), ("train", kept[cut:], args.generated_rows)):
        rows = rows + rng.sample(generated[split], min(extra, len(generated[split])))
        rng.shuffle(rows)
        save(args.out / f"{split}_mixed.jsonl", rows)
        kind = Counter(r["layout"] if r["layout"] in ("real", "written") else "generated" for r in rows)
        other = sum(r["expected"]["category"] == OTHER for r in rows)
        print(f"{split}: {len(rows)} sheets {dict(kind)}, {other} other, {Counter(r['lang'] for r in rows)}")
    return 0


async def run(args) -> int:
    s = get_settings()
    rng = random.Random(7)
    real = load(args.real / "pool.jsonl")
    kinds = json.loads((args.real / "kinds.json").read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)
    client = AsyncOpenAI(base_url=args.base_url, api_key=s.llm_api_key or "EMPTY", timeout=180)
    written = await write_sheets(client, args.model, requests(args.write, kinds, rng), args.concurrency)
    await client.close()
    save(args.out / "written.jsonl", written)  # kept, so a later failure does not cost it
    print(f"written: {len(written)} sheets", flush=True)
    kept = await answers(s, args.model, args.base_url, real + written, args.concurrency)
    save(args.out / "kept.jsonl", kept)
    return mix(args, kept)


def main(argv: list[str] | None = None) -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base-url", default=s.llm_base_url)
    ap.add_argument("--model", default=s.extract_model or s.llm_model)
    ap.add_argument("--real", type=Path, default=Path("data/lora/real"))
    ap.add_argument("--generated", type=Path, default=Path("data/lora/catalog"))
    ap.add_argument("--out", type=Path, default=Path("data/lora/distill"))
    ap.add_argument("--write", type=int, default=2200, help="how many sheets the big model writes")
    ap.add_argument("--generated-rows", type=int, default=400, help="how many generated sheets to mix in")
    ap.add_argument("--min-kept", type=int, default=1200)
    ap.add_argument("--concurrency", type=int, default=24)
    ap.add_argument("--reuse", action="store_true", help="only clean and mix again, without the server")
    args = ap.parse_args(argv)
    return mix(args, load(args.out / "kept.jsonl")) if args.reuse else asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
