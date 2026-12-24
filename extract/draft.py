"""Turn extracted products into draft files for review: products.csv + one Markdown sheet per SKU.

Guards that do not depend on the model
- Visibility is always internal and price and stock are always empty.
- Text that looks like a price or stock level is removed.
- A product that ingest would reject, or that would replace an existing one, goes to needs_review.jsonl.
"""

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from extract.client import Result
from extract.schema import ProductSheet

COLUMNS = [
    "sku",
    "name",
    "category",
    "manufacturer",
    "summary",
    "price",
    "currency",
    "price_valid_until",
    "price_visibility",
    "stock",
    "stock_location",
    "stock_as_of",
    "visibility",
]
REVIEW_FILE = "needs_review.jsonl"
_SKU = re.compile(r"[A-Z0-9][A-Z0-9-]{2,31}")
_COMMERCIAL_NAME = re.compile(
    r"\b(price|cost|list price|discount|stock|moq|minimum order|lead time|delivery|precio|costo|descuento|"
    r"existencias?|entrega)\b",
    re.I,
)
_MONEY = re.compile(
    r"(?:\b(?:USD|EUR|MXN|GBP)|US\$|[$€£])\s*\d|\d\s*(?:USD|EUR|MXN|GBP|dollars|euros|pesos)\b|\d\s*[€£]",
    re.I,
)


@dataclass
class DraftReport:
    drafted: list[str] = field(default_factory=list)
    review: list[dict] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def _line(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _cell(text: str) -> str:
    return _line(text).replace("|", "/")


def clean(product: ProductSheet) -> tuple[ProductSheet, list[str]]:
    """Drop commercial data the model should have ignored. Returns the product and what was removed."""
    removed, specs = [], []
    for s in product.specs:
        if _COMMERCIAL_NAME.search(s.name) or _MONEY.search(s.value):
            removed.append(f"spec {_line(s.name)!r}")
        elif _line(s.name) and _line(s.value):
            specs.append(s)
    summary = product.summary
    if summary and _MONEY.search(summary):
        removed.append("summary")
        summary = None
    return product.model_copy(update={"specs": specs, "summary": summary}), removed


def problems(p: ProductSheet, taken: set[str]) -> list[str]:
    out = []
    sku = _line(p.sku).upper()
    if not sku:
        out.append("missing sku")
    elif not _SKU.fullmatch(sku):
        out.append("sku: use A-Z, 0-9 and '-' (3-32 chars)")
    elif sku in taken:
        out.append(f"sku {sku} already exists; ingesting this would replace that product")
    if not _line(p.name):
        out.append("missing name")
    if not p.category:
        out.append("missing category")
    if any(_line(v)[:1] in ("=", "+", "@") for v in (p.name, p.manufacturer, p.summary)):
        out.append("text starts like a spreadsheet formula")
    return out


def _markdown(sku: str, p: ProductSheet) -> str:
    title = " ".join(x for x in (_line(p.manufacturer), _line(p.name)) if x)
    lines = [
        "---",
        f"sku: {sku}",
        f"title: {title} ({p.category})",
        "lang: en",
        "visibility: internal",
        "---",
    ]
    lines += [f"# {title}", ""]
    if p.summary:
        lines += [_line(p.summary).lstrip("#- "), ""]
    if p.specs:
        lines += ["## Specifications", "", "| Spec | Value |", "|---|---|"]
        lines += [f"| {_cell(s.name)} | {_cell(s.value)} |" for s in p.specs]
    return "\n".join(lines).rstrip() + "\n"


def write_drafts(results: list[Result], out: Path, existing_skus: set[str]) -> DraftReport:
    """`out` must be new or empty, so reviewed work is never overwritten."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise FileExistsError(f"{out} is not an empty folder")
    out.mkdir(parents=True, exist_ok=True)
    report, rows, taken = DraftReport(), [], {s.upper() for s in existing_skus}
    for r in results:
        if r.product is None:
            report.review.append({"source": r.id, "problems": [r.error], "raw": r.raw})
            continue
        p, removed = clean(r.product)
        report.removed += [f"{r.id}: {x}" for x in removed]
        issues = problems(p, taken)
        if issues:
            report.review.append({"source": r.id, "problems": issues, "product": p.model_dump()})
            continue
        sku = _line(p.sku).upper()
        taken.add(sku)
        rows.append(
            dict.fromkeys(COLUMNS, "")
            | {
                "sku": sku,
                "name": _line(p.name),
                "category": p.category,
                "manufacturer": _line(p.manufacturer),
                "summary": _line(p.summary),
                "price_visibility": "internal",
                "visibility": "internal",
            }
        )
        doc = out / "docs" / "en" / f"{sku}.md"
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(_markdown(sku, p), encoding="utf-8")
        report.drafted.append(sku)
    if rows:
        with (out / "products.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLUMNS)
            w.writeheader()
            w.writerows(rows)
    if report.review:
        text = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in report.review)
        (out / REVIEW_FILE).write_text(text, encoding="utf-8")
    return report


def read_reviewed(path: Path) -> list[Result]:
    """Read back a needs_review.jsonl that a person completed (fill in `product`)."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if row.get("product"):
                out.append(Result(row["source"], product=ProductSheet.model_validate(row["product"])))
            else:
                out.append(Result(row["source"], error="no product data", raw=row.get("raw", "")))
    return out
