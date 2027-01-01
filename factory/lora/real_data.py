"""Real product texts from the FDA device database (openFDA, CC0), to train and test on real wording.

uv run python -m factory.lora.real_data        # writes data/lora/real (gitignored), needs internet

- pool.jsonl: texts for training. The maker and the code are known; the teacher model writes the rest.
- test.jsonl: one text per maker, from makers that are not in the pool. A person checks the answers.
- kinds.json: names of device types, so the teacher can write sheets about many products.
"""

import argparse
import html
import json
import random
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

API = "https://api.fda.gov/device/"
PRODUCTS = [
    "patient monitor",
    "vital signs monitor",
    "infusion pump",
    "syringe pump",
    "pulse oximeter",
    "nebulizer",
    "oxygen concentrator",
    "autoclave",
    "sterilizer",
    "centrifuge",
    "microscope",
    "defibrillator",
    "hospital bed",
    "stretcher",
    "ventilator",
    "spirometer",
    "surgical light",
    "suction pump",
    "aspirator",
    "electrocardiograph",
    "ultrasound system",
    "x-ray system",
    "examination table",
    "thermometer",
    "blood pressure monitor",
    "wheelchair",
    "laryngoscope",
    "otoscope",
    "scale",
    "incubator",
    "laser",
    "glucose meter",
    "stethoscope",
    "walker",
    "mattress",
    "chair",
    "cabinet",
    "cart",
    "analyzer",
    "headlight",
    "tourniquet",
    "warmer",
    "stimulator",
    "electrosurgical",
    "camera",
    "dental unit",
    "curing light",
    "lift",
]  # noqa: SIM905
WORDS = (
    "weight capacity",
    "rechargeable battery",
    "dimensions",
    "rpm",
    "watts",
    "capacity",
    "kg",
    "power supply",
)
MEASURE = re.compile(
    r'\d(?:[\d.,/]*\d)? ?(?:kg|lbs?|mm|cm|in\b|inch|ft\b|V\b|W\b|Hz|mmHg|L\b|ml\b|hours?|°|rpm|%|")', re.I
)
MAX_PER_MAKER = 12
TEST_SHARE = 4  # one maker in four is kept for the test
HEADERS = (
    "{name}\n{maker}\nCat. {sku}\n{text}",
    "Product: {name}\nManufacturer: {maker}\nCatalog no.: {sku}\n\n{text}",
    "{maker} | {name} | {sku}\n{text}",
    "{text}\n\n{maker}, ref. {sku}",
    "Item {sku} - {name}\n{text}\nMade by {maker}",
    "{name};{sku};{maker};{text}",
)


def fetch(path: str, **params) -> list[dict]:
    url = f"{API}{path}.json?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310  # fixed https address
            return json.load(r)["results"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # openFDA says 404 when nothing matches
            return []
        raise


def useful(record: dict) -> bool:
    text = record.get("device_description") or ""
    known = record.get("catalog_number") and record.get("company_name") and record.get("brand_name")
    return bool(known) and 60 <= len(text) <= 1200 and len(MEASURE.findall(text)) >= 2


def for_test(maker: str) -> bool:
    return zlib.crc32(maker.lower().encode()) % TEST_SHARE == 0


def sheet(record: dict, rng: random.Random) -> dict:
    """The text is real. Only the order and the labels of the first lines are ours."""
    text = "\n".join(
        " ".join(ln.split()) for ln in html.unescape(record["device_description"]).splitlines() if ln.strip()
    )
    sku, maker = record["catalog_number"].strip(), " ".join(record["company_name"].split())
    name = " ".join(record["brand_name"].split())
    plain = re.sub(r"\W+", " ", name.lower()).strip()
    if plain in ("n a", "na", "none", "") or plain in re.sub(r"\W+", " ", f"{maker} {sku}".lower()):
        name = ""  # only the maker or the code again: leave it out
    head = rng.choice(HEADERS).format(name=name, maker=maker, sku=sku, text=text)
    head = re.sub(r"^(?:Product: |\| |;)?\n?|(?<=\|) \|| - (?=\n)", "", head) if not name else head
    head = head.replace("|  |", "|")
    return {
        "lang": "en",
        "layout": "real",
        "sheet": head.strip(),
        "known": {"sku": sku, "manufacturer": maker},
    }


def pick(records: list[dict], rng: random.Random) -> tuple[list[dict], list[dict]]:
    """(pool, test). Texts that differ only in numbers count once."""
    makers: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in records:
        if useful(r):
            key = re.sub(r"\d+", "#", " ".join(r["device_description"].split()).lower())
            makers[" ".join(r["company_name"].split())].setdefault(key, r)
    pool, test = [], []
    for maker in sorted(makers):
        rows = [makers[maker][k] for k in sorted(makers[maker])]
        rng.shuffle(rows)
        if for_test(maker):
            test.append(sheet(rows[0], rng))
        else:
            pool += [sheet(r, rng) for r in rows[:MAX_PER_MAKER]]
    for name, rows in (("real", pool), ("real-test", test)):
        rng.shuffle(rows)
        for i, row in enumerate(rows):
            row["id"] = f"{name}-{i:04d}"
    return pool, test


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path("data/lora/real"))
    args = ap.parse_args()
    queries = [f'device_description:"{q}"' for q in (*PRODUCTS, *WORDS)]
    with ThreadPoolExecutor(4) as threads:
        found = list(threads.map(lambda q: fetch("udi", search=q, limit=1000), queries))
        kinds = fetch("classification", limit=1000) + fetch("classification", limit=1000, skip=3000)
    pool, test = pick([r for rows in found for r in rows], random.Random(7))
    if not pool or not test:
        print("the FDA database gave no usable texts", file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("pool", pool), ("test", test)):
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        (args.out / f"{name}.jsonl").write_text(text, encoding="utf-8")
        makers = Counter(r["known"]["manufacturer"] for r in rows)
        print(f"{name}: {len(rows)} texts from {len(makers)} makers")
    names = sorted({k["device_name"] for k in kinds if len(k.get("device_name") or "") > 3})
    (args.out / "kinds.json").write_text(json.dumps(names, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"kinds: {len(names)} device types")
    return 0


if __name__ == "__main__":
    sys.exit(main())
