"""Turn extracted products into draft files for review: products.csv + one Markdown sheet per SKU.

Guards that do not depend on the model
- Visibility is always internal and price and stock are always empty.
- Text that looks like a price or stock level is removed. A name with a price goes to needs_review.jsonl.
- A product that ingest would reject, or that would replace an existing one, goes to needs_review.jsonl.
- sources.csv says which sheet each draft came from, and carries over the SKUs of earlier runs.
"""

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from extract.client import Result
from extract.schema import OTHER, ProductSheet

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
SOURCES_FILE = "sources.csv"  # not read by ingest
_SKU = re.compile(r"[A-Z0-9][A-Z0-9-]{2,31}")
_COMMERCIAL_NAME = re.compile(
    r"\b(price|msrp|cost|discount|stock|availability|moq|minimum order|lead time|delivery (time|date|terms)|"
    r"precio|costo|descuento|existencias?|disponibilidad|pedido m[ií]nimo|(tiempo|plazo|fecha) de entrega)\b"
    r"|^\s*(delivery|entrega)\s*$",  # "Oxygen delivery" is a real spec
    re.I,
)
# In a sentence the word alone is not enough: "low-cost" is fine, "14 units in stock" is not.
_COMMERCIAL_TEXT = re.compile(
    r"^(?=.*\d).*\b(price|msrp|cost|discount|stock|moq|minimum order|lead time|precio|costo|descuento|"
    r"existencias?|pedido m[ií]nimo)\b"
    r"|\b(delivery|entrega)\b.*\d+\s*(days?|weeks?|d[ií]as?|semanas?)\b",
    re.I | re.S,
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
    if summary and (_MONEY.search(summary) or _COMMERCIAL_TEXT.search(summary)):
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
    elif _MONEY.search(p.name or ""):
        out.append("price in the name")
    if p.category == OTHER:
        out.append("missing category")
    if any(_line(v)[:1] in ("=", "+", "@") for v in (p.name, p.manufacturer, p.summary)):
        out.append("text starts like a spreadsheet formula")
    return out


def _markdown(sku: str, p: ProductSheet, source: str) -> str:
    title = " ".join(x for x in (_line(p.manufacturer), _line(p.name)) if x)
    lines = [
        "---",
        f"sku: {sku}",
        f"title: {title} ({p.category})",
        "lang: en",
        "visibility: internal",
        f"source: {_line(source)}",  # for the reviewer; ingest ignores it
        "---",
    ]
    lines += [f"# {title}", ""]
    if p.summary:
        lines += [_line(p.summary).lstrip("#- "), ""]
    if p.specs:
        lines += ["## Specifications", "", "| Spec | Value |", "|---|---|"]
        lines += [f"| {_cell(s.name)} | {_cell(s.value)} |" for s in p.specs]
    return "\n".join(lines).rstrip() + "\n"


def drafted_before(review_file: Path) -> list[dict[str, str]]:
    """Rows of the sources.csv next to a review file: what earlier runs drafted."""
    path = review_file.parent / SOURCES_FILE
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_drafts(
    results: list[Result], out: Path, existing_skus: set[str], earlier: list[dict[str, str]] | None = None
) -> DraftReport:
    """`out` must be new or empty, so reviewed work is never overwritten. `earlier`: see drafted_before."""
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise FileExistsError(f"{out} is not an empty folder")
    out.mkdir(parents=True, exist_ok=True)
    report, rows, taken = DraftReport(), [], {s.upper() for s in existing_skus}
    sources = list(earlier or [])
    taken |= {row["sku"].upper() for row in sources}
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
        doc.write_text(_markdown(sku, p, r.id), encoding="utf-8")
        sources.append({"sku": sku, "source": _line(r.id), "folder": out.name})
        report.drafted.append(sku)
    if rows:
        with (out / "products.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLUMNS)
            w.writeheader()
            w.writerows(rows)
    with (out / SOURCES_FILE).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ("sku", "source", "folder"))
        w.writeheader()
        w.writerows(sources)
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
