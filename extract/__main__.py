"""Draft products from supplier sheets (.txt, .md, .html, .pdf, and scans with OCR).

uv run python -m extract sheets/ --out drafts/                      # model drafts, nothing is ingested
uv run python -m extract drafts/needs_review.jsonl --out drafts2/   # after a person filled the gaps
uv run python -m ingest drafts/                                     # after a person approved the drafts

Exit code: 0 all drafted · 1 some need review · 2 nothing was done.
"""

import argparse
import asyncio
import re
import sys
from pathlib import Path

from agent.catalog.memory import MemoryCatalog
from agent.config import get_settings
from agent.embeddings import get_embedder
from extract.client import Extractor, Result, ServerError, extract_many
from extract.draft import REVIEW_FILE, SOURCES_FILE, drafted_before, read_reviewed, write_drafts
from extract.ocr import IMAGE_SUFFIXES, OcrError, Page, doubt, join, read_pdf_pages, read_picture
from extract.prompts import STYLES
from ingest import DOC_SUFFIXES, load_catalog
from ingest.parsers import parse_doc, read_product_rows

MIN_PAGE_CHARS = 20  # fewer letters and digits than this: the page is probably a picture


def read_scan(path: Path, text: str = "") -> Page | None:
    """OCR for a picture, or for the PDF pages without text. None: every page has text already."""
    if path.suffix.lower() in IMAGE_SUFFIXES:
        return read_picture(path)
    pages = re.split(r"^## Page \d+$", text, flags=re.M)[1:]  # parse_doc puts this title on every page
    scanned = [i for i, p in enumerate(pages, 1) if sum(c.isalnum() for c in p) < MIN_PAGE_CHARS]
    if not scanned:
        return None
    read = read_pdf_pages(path, scanned)
    return join([read.get(i) or Page(p.strip(), 100) for i, p in enumerate(pages, 1)])


def read_sheets(path: Path) -> tuple[list[tuple[str, str]], list[Result]]:
    """(id, text) per file, plus a failed result for each file that cannot be read."""
    root = path if path.is_dir() else path.parent
    files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
    sheets, failed = [], []
    for f in files:
        if f.name.startswith(".") or f.name in ("Thumbs.db", "desktop.ini"):
            continue
        name = str(f.relative_to(root))
        suffix = f.suffix.lower()
        if suffix not in DOC_SUFFIXES | IMAGE_SUFFIXES:
            failed.append(Result(name, error=f"file type {f.suffix or '(none)'} is not supported"))
            continue
        try:
            doc = parse_doc(f, root) if suffix in DOC_SUFFIXES else None
            text = doc.text if doc else ""
            page = read_scan(f, text) if suffix in {".pdf"} | IMAGE_SUFFIXES else None
        except OcrError as exc:
            failed.append(Result(name, error=str(exc)))
            continue
        except ImportError:
            failed.append(Result(name, error="a scan: install the 'ocr' extra to read it"))
            continue
        except Exception as exc:  # one unreadable file must not stop the batch
            failed.append(Result(name, error=f"cannot read file: {type(exc).__name__}"))
            continue
        if page:
            print(f"ocr     {name}: confidence {page.confidence:.0f}")
            text = page.text
            if error := doubt(page):  # a wrong number looks as good as a right one
                failed.append(Result(name, error=error, raw=text))
                continue
        if text:
            sheets.append((name, text))
    return sheets, failed


def existing_skus(catalog: Path) -> set[str]:
    rows = [r for p in sorted(catalog.glob("products.*")) for r in read_product_rows(p)]
    return {r["sku"].upper() for r in rows if r.get("sku")}


async def run_model(args: argparse.Namespace, sheets: list[tuple[str, str]]) -> list[Result]:
    s = get_settings()
    ex = Extractor(args.base_url, args.model, args.prompt, s.llm_api_key, s.extract_timeout)
    try:
        return await extract_many(ex.extract, sheets, args.concurrency)
    finally:
        await ex.close()


def main(argv: list[str] | None = None) -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(
        prog="extract", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    ap.add_argument("path", type=Path, help="a sheet, a folder of sheets, or a completed needs_review.jsonl")
    ap.add_argument("--out", type=Path, required=True, help="new or empty folder for the drafts")
    ap.add_argument("--base-url", default=s.llm_base_url)
    ap.add_argument("--model", default=s.extract_model or s.llm_model, help="base model or adapter name")
    ap.add_argument("--prompt", choices=STYLES, default=s.extract_prompt)
    ap.add_argument("--concurrency", type=int, default=s.extract_concurrency)
    ap.add_argument("--catalog", type=Path, default=Path(s.catalog_path), help="its SKUs are not overwritten")
    args = ap.parse_args(argv)

    if not args.path.exists():
        print(f"not found: {args.path}", file=sys.stderr)
        return 2
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        print(f"--out must be a new or empty folder: {args.out}", file=sys.stderr)
        return 2

    earlier = []
    if args.path.suffix == ".jsonl":
        earlier = drafted_before(args.path)
        if not (args.path.parent / SOURCES_FILE).is_file():
            print(f"note: no {SOURCES_FILE} next to {args.path.name}: earlier drafts are not checked")
        try:
            results = read_reviewed(args.path)
        except (ValueError, KeyError) as exc:  # bad JSON or a product that breaks the schema
            print(f"cannot read {args.path}: {exc}", file=sys.stderr)
            return 2
    else:
        sheets, results = read_sheets(args.path)
        if sheets:
            print(f"model={args.model} prompt={args.prompt} sheets={len(sheets)}")
            try:
                results += asyncio.run(run_model(args, sheets))
            except ServerError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
    if not results:
        print("nothing to extract", file=sys.stderr)
        return 2

    if s.store == "pg":
        print(f"note: only SKUs in {args.catalog} are checked for duplicates, not the database")
    report = write_drafts(results, args.out, existing_skus(args.catalog), earlier)
    for item in report.removed:
        print(f"removed {item}")
    for item in report.review:
        print(f"review  {item['source']}: {'; '.join(item['problems'])}")
    print(f"drafted={len(report.drafted)} needs_review={len(report.review)}")
    if report.review:
        print(f"fill the gaps in {args.out / REVIEW_FILE}, then run extract on that file")

    check = load_catalog(args.out, MemoryCatalog(get_embedder("hash")), dry_run=True)
    print(f"ingest dry run: {check.summary()}")
    for r in check.rejects:
        print(f"reject  {r}")
    return 1 if report.review or check.rejects else 0


if __name__ == "__main__":
    sys.exit(main())
