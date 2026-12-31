"""Text from pictures with Tesseract (CPU). Needs the `ocr` extra and the tesseract program:

sudo apt install tesseract-ocr tesseract-ocr-spa    # Ubuntu / Debian
"""

import csv
import io
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
MIN_CONFIDENCE = 60  # mean word confidence, 0-100. Below this a person reads the page.
PDF_DPI = 200
# "S560" is often read as "$560", which then looks like a price.
_CODE = re.compile(r"\b[A-Z0-9]+(?:-[A-Z0-9]+)+\b")
_CODE_DOLLAR = re.compile(r"(?<=[A-Z0-9]-)\$(?=\d)")
_DOLLAR = re.compile(r"(?<!\S)\$(\d{2,4})(?![\d.,]*\d)")
_NAME_DOLLAR = re.compile(
    r"\b(?!(?:Price|Precio|Cost|Costo|Total|MSRP|USD|MXN)\b)[A-Z][a-z]{3,} \$\d{2,4}(?![\d.,]*\d)"
)


class OcrError(Exception):
    """The page cannot be read here. The message goes to the reviewer."""


@dataclass
class Page:
    text: str
    confidence: float  # mean of the words, weighted by their length; 0 when there are none


def read_image(image) -> Page:
    """`image` is a PIL image."""
    from PIL import ImageFilter, ImageOps  # optional

    program = shutil.which("tesseract")
    if not program:
        raise OcrError("a scan, and tesseract is not installed")
    gray = ImageOps.exif_transpose(image).convert("L").filter(ImageFilter.MedianFilter(3))
    png = io.BytesIO()
    ImageOps.autocontrast(_flatten(gray), cutoff=(1, 20)).save(png, "PNG")
    try:
        run = subprocess.run(  # noqa: S603 - fixed arguments. psm 6: one block of text, which keeps "label   value" on one line
            [program, "-", "-", "-l", "spa+eng", "--psm", "6", "tsv"],
            input=png.getvalue(),
            capture_output=True,
            timeout=60,
            env=os.environ | {"OMP_THREAD_LIMIT": "1"},
        )
    except subprocess.TimeoutExpired as exc:
        raise OcrError("OCR took too long") from exc
    if run.returncode:
        raise OcrError(f"OCR failed: {run.stderr.decode(errors='replace').strip()[-200:]}")
    return _page(run.stdout.decode("utf-8", errors="replace"))


def fix_dollars(text: str) -> str:
    """Turn $560 back into S560, only when a product code on the page proves it."""
    text = _CODE_DOLLAR.sub("S", text)
    codes = _CODE.findall(text)
    return _DOLLAR.sub(lambda m: f"S{m[1]}" if any(c.endswith(f"S{m[1]}") for c in codes) else m[0], text)


def doubt(page: Page) -> str | None:
    """Why a person must read this scan, or None."""
    if page.confidence < MIN_CONFIDENCE:
        return f"the scan is not clear enough (confidence {page.confidence:.0f} of 100)"
    if m := _NAME_DOLLAR.search(page.text):
        return f"{m[0]!r} may be a model number read as a price"
    return None


def _flatten(gray):
    """Remove stains and shadows: subtract the paper, which is the brightest value around each point."""
    from PIL import Image, ImageChops, ImageFilter, ImageOps

    small = gray.resize((max(1, gray.width // 8), max(1, gray.height // 8)), Image.Resampling.BOX)
    paper = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(3)).resize(gray.size)
    return ImageOps.invert(ImageChops.subtract(paper, gray))


def _page(tsv: str) -> Page:
    lines: dict[tuple, list[str]] = {}
    weight = total = 0.0
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        word, conf = (row.get("text") or "").strip(), float(row["conf"])
        if word and conf >= 0:
            lines.setdefault((row["block_num"], row["par_num"], row["line_num"]), []).append(word)
            weight += len(word)
            total += conf * len(word)
    text = "\n".join(" ".join(ws) for ws in lines.values())
    return Page(fix_dollars(text), total / weight if weight else 0.0)


def read_picture(path: Path) -> Page:
    from PIL import Image, ImageSequence  # optional

    with Image.open(path) as im:  # a TIFF can hold several pages
        return join([read_image(frame.copy()) for frame in ImageSequence.Iterator(im)])


def read_pdf_pages(path: Path, numbers: list[int]) -> dict[int, Page]:
    """OCR of the given pages, counted from 1."""
    import pypdfium2  # optional

    pdf = pypdfium2.PdfDocument(path)
    try:
        return {n: read_image(pdf[n - 1].render(scale=PDF_DPI / 72).to_pil()) for n in numbers}
    finally:
        pdf.close()


def join(pages: list[Page]) -> Page:
    """The worst page decides: one bad page can hide one wrong value."""
    return Page("\n\n".join(p.text for p in pages), min((p.confidence for p in pages), default=0.0))
