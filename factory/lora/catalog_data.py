"""Synthetic supplier sheets with known answers, for training and scoring the `catalog` adapter.

uv run python -m factory.lora.catalog_data --out data/lora/catalog

Each row starts from a made-up product, then the product is written as a messy sheet, so the expected
answer is always right. Same seed, same files.
"""

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from factory.lora.catalog_terms import (
    BRANDS,
    ENDINGS,
    EXTRAS,
    KINDS,
    OTHERS,
    PARTS,
    SENTENCES,
    STEMS,
    UNIT_EN,
    UNIT_ES,
    SpecKind,
)

SIZES = {"train": 1200, "val": 150, "test": 100}
OTHER_EVERY = 4  # one product in four fits no category
SEED = 7

NO_VALUE = {"en": ("N/A", "TBD", "-", "on request"), "es": ("N/D", "por definir", "-", "consultar")}
WORDS = {
    "en": {
        "product": ("Product", "Model", "Item"),
        "type": ("Type", "Description"),
        "maker": ("Manufacturer", "Mfr", "Brand"),
        "sku": ("SKU", "Ref.", "Code", "P/N"),
        "noise": (
            "Price: USD {p}",
            "List price {p} USD (excl. tax)",
            "Stock: {n} units",
            "MOQ: {m}",
            "Lead time: {d} days",
            "Contact: sales@example.com",
            "Prices may change without notice.",
            "Quote no. {q}",
        ),
        "hello": ("Hi, here is the information you asked for.", "Good morning, details below."),
        "bye": ("Best regards", "Thanks, sales team"),
        "is": "The {name} is a product of type {noun}.",
        "maker_line": "Made by {maker}.",
        "sku_line": "Order code {sku}.",
        "by": ("by {}", "made by {}", "from {}", "{}", "{} (maker)"),
    },
    "es": {
        "product": ("Producto", "Modelo", "Artículo"),
        "type": ("Tipo", "Descripción"),
        "maker": ("Fabricante", "Fab.", "Marca"),
        "sku": ("SKU", "Ref.", "Código", "Cód."),
        "noise": (
            "Precio: USD {p}",
            "Precio de lista {p} USD (sin IVA)",
            "Existencias: {n} pzas",
            "Pedido mínimo: {m}",
            "Entrega: {d} días",
            "Contacto: ventas@example.com",
            "Precios sujetos a cambio sin previo aviso.",
            "Cotización no. {q}",
        ),
        "hello": ("Hola, le comparto la información solicitada.", "Buen día, detalles a continuación."),
        "bye": ("Saludos cordiales", "Gracias, equipo de ventas"),
        "is": "El {name} es un producto de tipo {noun}.",
        "maker_line": "Fabricado por {maker}.",
        "sku_line": "Código de pedido {sku}.",
        "by": ("de {}", "fabricado por {}", "marca {}", "{}", "{} (fabricante)"),
    },
}


def _number(value: float) -> str:
    return f"{value:g}" if value < 1e5 else str(int(value))


def _spec(rng: random.Random, kind: SpecKind, lang: str) -> tuple[dict, dict, str, str]:
    """(expected spec, accepted spellings, label in the sheet, value in the sheet)."""
    label = rng.choice(kind.labels_es if lang == "es" else kind.labels_en)
    accept: dict = {"names": sorted({*kind.labels_en, *kind.labels_es} - {kind.en})}
    if kind.options:
        en, es = rng.choice(kind.options)
        return {"name": kind.en, "value": en}, accept, label, es if lang == "es" else en
    if kind.span:
        low = rng.randint(int(kind.low), int(kind.high) - 1)
        high = rng.randint(low + 1, int(kind.high))
        unit = rng.choice((UNIT_ES if lang == "es" else UNIT_EN).get(kind.unit, (kind.unit,)))
        to = rng.choice((" - ", "-", " a " if lang == "es" else " to "))
        return (
            {"name": kind.en, "value": f"{low} to {high} {kind.unit}"},
            accept,
            label,
            f"{low}{to}{high} {unit}",
        )
    steps = round((kind.high - kind.low) / kind.step)
    number = _number(round(kind.low + kind.step * rng.randint(0, steps), 2))
    shown = number.replace(".", ",") if lang == "es" and rng.random() < 0.6 else number
    if not kind.unit:
        return {"name": kind.en, "value": number}, accept, label, shown
    unit = rng.choice((UNIT_ES if lang == "es" else UNIT_EN).get(kind.unit, (kind.unit,)))
    gap = "" if unit in ('"', "%") or rng.random() < 0.2 else " "
    return {"name": kind.en, "value": f"{number} {kind.unit}"}, accept, label, f"{shown}{gap}{unit}"


def _typo(rng: random.Random, text: str) -> str:
    """Light OCR noise for labels and prose. Names, codes and values are never damaged."""
    if len(text) < 6 or rng.random() > 0.15:
        return text
    i = rng.randrange(1, len(text) - 2)
    if not text[i : i + 2].isalpha():
        return text
    return rng.choice((text[:i] + text[i + 1] + text[i] + text[i + 2 :], text[:i] + text[i + 1 :]))


# --- layouts: (rng, words, sheet parts) -> text ---------------------------------------------------------


def _head(rng: random.Random, w: dict, s: dict) -> list[tuple[str, str]]:
    rows = [(rng.choice(w["product"]), s["name"]), (rng.choice(w["type"]), s["noun"])]
    if s["maker"]:
        rows.append((rng.choice(w["maker"]), s["maker"]))
    if s["sku"]:
        rows.append((rng.choice(w["sku"]), s["sku"]))
    return rows


def _tail(s: dict) -> list[str]:
    return [s["about"]] if s["about"] else []


def _key_value(rng, w, s):
    sep = rng.choice((": ", " : ", " = ", ":"))
    return [f"{k}{sep}{v}" for k, v in _head(rng, w, s)] + _tail(s) + [f"{k}{sep}{v}" for k, v in s["specs"]]


def _broken_table(rng, w, s):
    lines = [f"| {k} | {v} |" for k, v in _head(rng, w, s) + s["specs"]]
    lines = [rng.choice((ln, ln, ln[2:], ln[:-2])) for ln in lines]
    return _tail(s) + lines


def _inline(rng, w, s):
    sep = rng.choice((" · ", " / ", "; "))
    head = f"{s['name']} - {s['noun']}"
    ids = sep.join(f"{k} {v}" for k, v in _head(rng, w, s)[2:])
    return [x for x in (head, ids) if x] + _tail(s) + [sep.join(f"{k} {v}" for k, v in s["specs"])]


def _columns(rng, w, s):
    rows = _head(rng, w, s) + s["specs"]
    width = max(len(k) for k, _ in rows) + rng.randint(2, 6)
    return [f"{k:<{width}}{v}" for k, v in rows] + _tail(s)


def _bullets(rng, w, s):
    mark = rng.choice(("- ", "* ", "• "))
    ids = [f"{k}: {v}" for k, v in _head(rng, w, s)[2:]]
    return [f"{s['name']} ({s['noun']})", *ids, *_tail(s)] + [f"{mark}{k} {v}" for k, v in s["specs"]]


def _semicolons(rng, w, s):
    return [
        f'{k};"{v}"' if " " in v and '"' not in v else f"{k};{v}" for k, v in _head(rng, w, s) + s["specs"]
    ] + [f";{t}" for t in _tail(s)]


def _two_per_line(rng, w, s):
    cells = [f"{k}: {v}" for k, v in s["specs"]]
    pairs = ["     ".join(cells[i : i + 2]) for i in range(0, len(cells), 2)]
    return [f"{k}: {v}" for k, v in _head(rng, w, s)] + pairs + _tail(s)


def _email(rng, w, s):
    body = [w["is"].format(name=s["name"], noun=s["noun"])]
    if s["maker"]:
        body.append(w["maker_line"].format(maker=s["maker"]))
    if s["sku"]:
        body.append(w["sku_line"].format(sku=s["sku"]))
    specs = ", ".join(f"{k.lower()} {v}" for k, v in s["specs"])
    return [rng.choice(w["hello"]), "", " ".join(body + _tail(s) + [specs + "."]), "", rng.choice(w["bye"])]


def _header_row(rng, w, s):
    rows = _head(rng, w, s) + s["specs"]
    sep = rng.choice((" | ", "\t"))
    return [sep.join(k for k, _ in rows), sep.join(v for _, v in rows)] + _tail(s)


def _value_below(rng, w, s):
    return [x for k, v in _head(rng, w, s) + s["specs"] for x in (k.upper(), f"   {v}")] + _tail(s)


def _no_labels(rng, w, s):
    """Who made it and the code come without a label, as on a flyer."""
    by = rng.choice(w["by"]).format(s["maker"]) if s["maker"] else None
    top = [s["name"], by, s["sku"]]
    if rng.random() < 0.5:
        rng.shuffle(top)
    top = [x for x in top if x]
    if rng.random() < 0.4:
        top = [rng.choice((" / ", " | ", ", ", " - ")).join(top)]
    top.insert(rng.choice((0, 0, len(top))), s["noun"].capitalize())
    sep = rng.choice((" ", ": ", " .... "))
    return top + [f"{k}{sep}{v}" for k, v in s["specs"]] + _tail(s)


def _running_text(rng, w, s):
    by = f" {rng.choice(w['by']).format(s['maker'])}" if s["maker"] else ""
    code = f" ({s['sku']})" if s["sku"] else ""
    specs = rng.choice((", ", "; ", ". ")).join(f"{k} {v}" for k, v in s["specs"])
    return [f"{s['name']}{code}, {s['noun']}{by}. {specs}.", *_tail(s)]


SEEN_LAYOUTS: dict[str, Callable] = {
    "key_value": _key_value,
    "broken_table": _broken_table,
    "inline": _inline,
    "columns": _columns,
    "bullets": _bullets,
    "semicolons": _semicolons,
    "two_per_line": _two_per_line,
    "email": _email,
    "no_labels": _no_labels,
    "running_text": _running_text,
}
UNSEEN_LAYOUTS: dict[str, Callable] = {"header_row": _header_row, "value_below": _value_below}


# --- rows -----------------------------------------------------------------------------------------------


def _model(rng: random.Random) -> str:
    number = rng.randint(1, 99)
    return rng.choice(
        (f"{rng.choice(('', 'X', 'S'))}{number * 10}", f"{number}", f"{rng.choice('ACDHKT')}{number % 9 + 1}")
        + (f"{rng.choice(('Plus', 'Lite', 'Max', 'II'))}", f"{rng.choice('BEFGLR')}-{number}")
    )


def _sku(rng: random.Random, maker: str | None, name: str, model: str) -> str:
    head = (maker or name)[:2].upper()
    mid = "".join(rng.choices("ABCDEFGHKLMNPRSTVX", k=2))
    n = rng.randint(100, 9999)
    return rng.choice(
        (f"{head}-{mid}-{model.upper()}",) * 3
        + (
            f"{head}{n}",
            f"{n}-{mid}",
            f"{head}.{n}.{mid}",
            f"{rng.randint(10, 99)}.{n}",
            f"{head} {n}",
            f"{mid}/{n}",
        )
    )


def _sentence(rng: random.Random, pool: str) -> tuple[str, str]:
    what = rng.choice(("place", "feature"))
    en, es = rng.choice(SENTENCES[what])
    part_en, part_es = rng.choice(PARTS[pool][what])
    return en.format(part_en), es.format(part_es)


def make_row(rng: random.Random, split: str, i: int, used: set[str]) -> dict:
    pool = "test" if split == "test" else "train"
    other = i % OTHER_EVERY == 0
    kind = (
        OTHERS[pool][i // OTHER_EVERY % len(OTHERS[pool])]
        if other
        else KINDS[(i - i // OTHER_EVERY - 1) % len(KINDS)]
    )
    lang = rng.choice(("en", "es"))
    if split == "test" and (i // len(KINDS) + i) % 2:
        layout, render = rng.choice(list(UNSEEN_LAYOUTS.items()))
    else:
        layout, render = rng.choice(list(SEEN_LAYOUTS.items()))

    while True:
        model = _model(rng)
        name = f"{rng.choice(STEMS[pool])}{rng.choice(ENDINGS)} {model}"
        if name not in used:
            used.add(name)
            break
    maker = rng.choice(BRANDS[pool]) if rng.random() < 0.8 else None
    sku = None
    if rng.random() < 0.6:
        while sku is None or sku in used:
            sku = _sku(rng, maker, name, model)
        used.add(sku)
    about = None
    if rng.random() < 0.7:
        fixed = kind.summaries and rng.random() < 0.3
        about = rng.choice(kind.summaries) if fixed else _sentence(rng, pool)

    chosen = rng.sample(kind.specs, rng.randint(min(2, len(kind.specs)), len(kind.specs)))
    names = {k.en for k in chosen}
    chosen += [k for k in rng.sample(EXTRAS, rng.randint(0, 4)) if k.en not in names]
    rng.shuffle(chosen)
    specs, accept, shown = [], {}, []
    for n, k in enumerate(chosen):
        spec, ok, label, value = _spec(rng, k, lang)
        if n == len(chosen) - 1 and rng.random() < 0.4:  # listed, but with no value: must be left out
            shown.append((_typo(rng, label), rng.choice(NO_VALUE[lang])))
            continue
        specs.append(spec)
        accept[spec["name"]] = ok
        shown.append((_typo(rng, label), value))
    order = list(range(len(shown)))
    rng.shuffle(order)

    w = WORDS[lang]
    sheet = {
        "name": name,
        "noun": rng.choice(kind.nouns_es if lang == "es" else kind.nouns_en),
        "maker": maker,
        "sku": sku,
        "about": _typo(rng, about[lang == "es"]) if about else None,
        "specs": [shown[j] for j in order],
    }
    lines = render(rng, w, sheet)
    price = rng.randint(4, 9000) * 10
    money = f"{price:,}.00" if lang == "en" else f"{price:,}".replace(",", ".") + ",00"
    for text in rng.sample(w["noise"], rng.randint(1, 4)):
        text = text.format(
            p=money,
            n=rng.randint(0, 90),
            m=rng.randint(1, 20),
            d=rng.randint(5, 90),
            q=rng.randint(1000, 9999),
        )
        lines.insert(rng.choice((0, len(lines))), text)
    return {
        "id": f"{split}-{i:04d}",
        "split": split,
        "lang": lang,
        "layout": layout,
        "sheet": "\n".join(lines),
        "expected": {
            "sku": sku,
            "name": name,
            "manufacturer": maker,
            "category": kind.category,
            "summary": about[0] if about else None,
            "specs": [specs[j] for j in order if j < len(specs)],
        },
        "accept": accept,
    }


def build(seed: int = SEED, sizes: dict[str, int] | None = None) -> dict[str, list[dict]]:
    used: set[str] = set()
    out = {}
    for split, size in (sizes or SIZES).items():
        rng = random.Random(f"{seed}-{split}")
        out[split] = [make_row(rng, split, i, used) for i in range(size)]
    return out


def check_leaks(data: dict[str, list[dict]]) -> list[str]:
    """Reasons why test rows would not be an honest test. Empty when all is well."""
    problems = []
    learned = data["train"] + data["val"]
    for field in ("name", "sku", "manufacturer"):
        seen = {r["expected"][field] for r in learned} - {None}
        both = seen & {r["expected"][field] for r in data["test"]}
        if both:
            problems.append(f"{field} in train and test: {sorted(both)[:3]}")
    others = [{n for k in OTHERS[pool] for n in k.nouns_en + k.nouns_es} for pool in ("train", "test")]
    if others[0] & others[1]:
        problems.append("a product without a category is in train and test")
    if {r["sheet"] for r in learned} & {r["sheet"] for r in data["test"]}:
        problems.append("same sheet in train and test")
    if {r["layout"] for r in learned} & set(UNSEEN_LAYOUTS):
        problems.append("a test-only layout is in train")
    if not {r["layout"] for r in data["test"]} >= set(UNSEEN_LAYOUTS):
        problems.append("test has no rows for a test-only layout")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path("data/lora/catalog"))
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()
    data = build(args.seed)
    problems = check_leaks(data)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    for split, rows in data.items():
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        (args.out / f"{split}.jsonl").write_text(text, encoding="utf-8")
        print(f"{split}: {len(rows)} rows, layouts {dict(Counter(r['layout'] for r in rows))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
