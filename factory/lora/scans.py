"""Turn the synthetic sheets into scans and read them back with OCR, to train and score on real OCR mistakes.

uv run python -m factory.lora.catalog_data     # first: the clean sheets
uv run python -m factory.lora.scans            # needs tesseract, fonts-dejavu and fonts-liberation

Writes next to the clean files
- test_scan.jsonl: every test sheet as OCR text. Compare its score with test.jsonl.
- train_mixed.jsonl, val_mixed.jsonl: a third of the sheets as OCR text, the rest clean. A scan is used only
  if every code and number survived, so the adapter is never taught to guess a value it cannot see.
- scan_samples/: a few images to look at.
"""

import argparse
import io
import json
import random
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from extract.ocr import Page, doubt, read_image

FONTS = (
    "dejavu/DejaVuSans.ttf",
    "dejavu/DejaVuSansMono.ttf",
    "liberation/LiberationSerif-Regular.ttf",
    "liberation/LiberationSans-Regular.ttf",
)
FONT_DIR = Path("/usr/share/fonts/truetype")
# blur radius, noise, ink darkness, stains, tilt in degrees, JPEG quality
LEVELS = {
    "light": (0.5, 8, 30, 0, 0.4, 80),
    "medium": (0.9, 22, 80, 2, 0.9, 50),
    "heavy": (1.15, 32, 100, 4, 1.5, 35),
}
SCANNED_SHARE = 1 / 3


def render(text: str, level: str, seed: str):
    """A page that looks printed, handled and scanned. Same seed, same image."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    rng = random.Random(seed)
    blur, noise, ink, stains, tilt, quality = LEVELS[level]
    font = ImageFont.truetype(str(FONT_DIR / rng.choice(FONTS)), rng.randint(21, 26))
    lines = [ln.expandtabs(8) for ln in text.splitlines()]
    lines = [part for ln in lines for part in _wrap(ln, font)]
    wide = int(max(font.getlength(ln) for ln in lines))
    im = Image.new("L", (wide + 160, 38 * len(lines) + 160), 246)
    for i, ln in enumerate(lines):
        ImageDraw.Draw(im).text((80, 80 + 38 * i), ln, font=font, fill=ink)
    for _ in range(stains):  # coffee, not ink: it lowers the contrast under it
        x, y0, r = rng.randrange(im.width), rng.randrange(im.height), rng.randint(40, 130)
        spot = Image.new("L", im.size, 0)
        ImageDraw.Draw(spot).ellipse((x - r, y0 - r, x + r, y0 + r), fill=rng.randint(50, 110))
        im.paste(150, mask=spot.filter(ImageFilter.GaussianBlur(12)))
    im = im.rotate(rng.uniform(-tilt, tilt), expand=True, fillcolor=246, resample=Image.Resampling.BICUBIC)
    im = im.filter(ImageFilter.GaussianBlur(blur))
    grain = Image.frombytes("L", im.size, rng.randbytes(im.width * im.height))
    im = Image.blend(im, grain, noise / 255)
    jpeg = io.BytesIO()
    im.save(jpeg, "JPEG", quality=quality)
    return Image.open(jpeg)


def _wrap(line: str, font, width: int = 1500) -> list[str]:
    out = [line]
    while font.getlength(out[-1]) > width:
        cut = len(out[-1])
        while font.getlength(out[-1][:cut]) > width:
            cut = max(out[-1].rfind(" ", 0, cut), 0) or cut - 1
        out[-1:] = [out[-1][:cut], out[-1][cut:].lstrip()]
    return out


def cer(truth: str, read: str) -> float:
    """Character error rate: edits needed / characters in the truth. Spaces and line breaks count as one."""
    a, b = " ".join(truth.split()), " ".join(read.split())
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1] / max(1, len(a))


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", text)}


def facts(row: dict) -> list[tuple[str, bool]]:
    """(kind, still readable in row["sheet"]) for every code, name and number of the answer."""
    text, want = " ".join(row["sheet"].split()), row["expected"]
    out = [(k, want[k] in text) for k in ("name", "sku", "manufacturer") if want[k]]
    seen = _numbers(text)
    out += [("number", _numbers(s["value"]) <= seen) for s in want["specs"] if _numbers(s["value"])]
    return out


def scan(row: dict) -> dict:
    level = random.Random(row["id"]).choice(list(LEVELS))
    page: Page = read_image(render(row["sheet"], level, row["id"]))
    return row | {
        "sheet": page.text,
        "scan": level,
        "confidence": round(page.confidence, 1),
        "doubt": doubt(page),
        "cer": round(cer(row["sheet"], page.text), 4),
    }


def report(rows: list[dict]) -> str:
    out = [
        f"{'scan':<8}{'sheets':>7}{'letters wrong %':>17}{'numbers read %':>16}"
        f"{'codes read %':>14}{'confidence':>12}"
    ]
    for level in ("all", *LEVELS):
        some = [r for r in rows if level in ("all", r["scan"])]
        if not some:
            continue
        found = [f for r in some for f in facts(r)]

        def share(kind, found=found):
            hits = [ok for k, ok in found if k == kind]
            return 100 * sum(hits) / max(1, len(hits))

        mean = {k: sum(r[k] for r in some) / len(some) for k in ("cer", "confidence")}
        out.append(
            f"{level:<8}{len(some):>7}{100 * mean['cer']:>17.1f}{share('number'):>16.1f}{share('sku'):>14.1f}"
            f"{mean['confidence']:>12.1f}"
        )
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--data", type=Path, default=Path("data/lora/catalog"))
    ap.add_argument("--jobs", type=int, default=4)
    args = ap.parse_args()

    def load(split):
        return [
            json.loads(ln) for ln in (args.data / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()
        ]

    def save(name, rows):
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        (args.data / f"{name}.jsonl").write_text(text, encoding="utf-8")

    with ThreadPoolExecutor(args.jobs) as pool:
        test = list(pool.map(scan, load("test")))
        save("test_scan", test)
        print(f"test_scan: {len(test)} rows\n{report(test)}")
        for split in ("train", "val"):
            rows = load(split)
            chosen = {r["id"] for r in random.Random(split).sample(rows, round(len(rows) * SCANNED_SHARE))}
            scans = {r["id"]: r for r in pool.map(scan, [r for r in rows if r["id"] in chosen])}
            usable = {i: r for i, r in scans.items() if all(ok for _, ok in facts(r))}
            save(f"{split}_mixed", [usable.get(r["id"], r) for r in rows])
            print(
                f"{split}_mixed: {len(rows)} rows, {len(usable)} as scans "
                f"({len(scans) - len(usable)} unreadable, kept clean)"
            )
    samples = args.data / "scan_samples"
    samples.mkdir(exist_ok=True)
    for level in LEVELS:
        row = next(r for r in load("test") if random.Random(r["id"]).choice(list(LEVELS)) == level)
        render(row["sheet"], level, row["id"]).save(samples / f"{level}.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
