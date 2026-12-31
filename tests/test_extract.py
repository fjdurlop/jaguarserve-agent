"""Extraction: schema, client against a fake server, draft guards, CLI."""

import asyncio
import csv
import json
from pathlib import Path

import httpx
import pytest

import extract.__main__ as cli
from agent.catalog.memory import MemoryCatalog
from agent.config import get_settings
from agent.embeddings import get_embedder
from extract.client import MAX_SHEET_CHARS, Extractor, Result, ServerError, extract_many
from extract.draft import REVIEW_FILE, clean, drafted_before, read_reviewed, write_drafts
from extract.prompts import EXAMPLES, RULES, build_messages
from extract.schema import CATEGORIES, ProductSheet, response_format
from factory.lora.catalog_data import build
from ingest import load_catalog
from ingest.parsers import Doc

DEMO = Path("data/demo_catalog")


def product(**over) -> ProductSheet:
    base = {
        "sku": "AB-US-1",
        "name": "Altoscan 1",
        "manufacturer": "Belmarix",
        "category": "ultrasound",
        "summary": "Portable ultrasound.",
        "specs": [{"name": "Battery", "value": "2.5 h"}],
    }
    return ProductSheet.model_validate(base | over)


def fake_server(answer="", status=200, finish="stop", seen=None, exc=None) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(json.loads(request.content))
        if exc:
            raise exc
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "x"}})
        choice = {"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": answer}}
        body = {"id": "1", "object": "chat.completion", "created": 0, "model": "m", "choices": [choice]}
        return httpx.Response(200, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


def extractor(**kw) -> Extractor:
    return Extractor("http://test/v1", "catalog", "short", http_client=fake_server(**kw))


# --- schema and prompts ---


def test_categories_cover_the_demo_catalog():
    with (DEMO / "products.csv").open(encoding="utf-8") as f:
        assert {r["category"].lower() for r in csv.DictReader(f)} == set(CATEGORIES)


def test_every_key_is_required():
    schema = response_format()["json_schema"]["schema"]
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False


def test_prompts():
    assert len(build_messages("sheet", "short")) == 2
    few = build_messages("sheet", "fewshot")
    assert few[0]["content"] == RULES and few[-1]["content"] == "sheet"
    for _, answer in EXAMPLES:
        ProductSheet.model_validate(answer)
    with pytest.raises(ValueError, match="unknown prompt"):
        build_messages("sheet", "other")


# --- client ---


async def test_request_and_answer():
    seen: list[dict] = []
    res = await extractor(answer=product().model_dump_json(), seen=seen).extract("a", "sheet")
    assert res.product == product() and res.error is None
    assert seen[0]["model"] == "catalog" and seen[0]["temperature"] == 0
    assert seen[0]["response_format"]["type"] == "json_schema"
    assert seen[0]["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize(
    ("server", "error"),
    [
        ({"answer": "not json"}, "not valid"),
        ({"answer": '{"name": "x"}'}, "not valid"),
        ({"answer": "{", "finish": "length"}, "token limit"),
        ({"status": 400}, "400"),
        ({"exc": httpx.ReadTimeout("slow")}, "timeout"),
    ],
)
async def test_bad_answers_fail_one_sheet(server, error):
    res = await extractor(**server).extract("a", "sheet")
    assert res.product is None and error in res.error


@pytest.mark.parametrize("server", [{"status": 404}, {"exc": httpx.ConnectError("down")}])
async def test_unknown_model_or_no_server_stops_the_run(server):
    with pytest.raises(ServerError):
        await extract_many(extractor(**server).extract, [("a", "x"), ("b", "y")], 2)


async def test_empty_and_huge_sheets_are_not_sent():
    seen: list[dict] = []
    ex = extractor(seen=seen)
    assert (await ex.extract("a", "  ")).error == "empty sheet"
    assert "longer" in (await ex.extract("b", "x" * (MAX_SHEET_CHARS + 1))).error
    assert seen == []


async def test_concurrency_is_bounded_and_order_kept():
    running = peak = 0

    async def slow(i, _):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return Result(i)

    out = await extract_many(slow, [(str(i), "") for i in range(9)], 3)
    assert peak == 3 and [r.id for r in out] == [str(i) for i in range(9)]


# --- drafts ---


def test_draft_passes_ingest_and_stays_internal(tmp_path):
    p = product(name="Alto|scan\n1", specs=[{"name": "Battery", "value": "2.5 h | spare"}])
    report = write_drafts([Result("a", product=p)], tmp_path / "d", set())
    assert report.drafted == ["AB-US-1"] and not report.review
    store = MemoryCatalog(get_embedder("hash"))
    loaded = load_catalog(tmp_path / "d", store)
    assert (loaded.products, loaded.documents, loaded.rejects) == (1, 1, [])
    got = next(iter(store.products.values()))
    assert got.visibility == got.price_visibility == "internal"
    assert got.price is None and got.stock is None
    assert got.specs == {"Battery": "2.5 h / spare"}


def test_prices_and_stock_are_removed(tmp_path):
    p = product(
        summary="Only USD 900 today",
        specs=[
            {"name": "List price", "value": "18,900"},
            {"name": "Stock", "value": "4"},
            {"name": "Offer", "value": "$ 900"},
            {"name": "Weight", "value": "4.8 kg"},
        ],
    )
    report = write_drafts([Result("a", product=p)], tmp_path / "d", set())
    assert len(report.removed) == 4
    text = "".join(f.read_text() for f in (tmp_path / "d").rglob("*.*") if f.is_file())
    assert "900" not in text and "Stock" not in text and "4.8 kg" in text


@pytest.mark.parametrize(
    "over",
    [
        {"summary": "Only 18,900 this month, 14 units in stock"},
        {"summary": "Precio 18.900, buen equipo"},
        {"summary": "Quiet unit, delivery in 5 days"},
        {"specs": [{"name": "Availability", "value": "14 units"}]},
        {"specs": [{"name": "MSRP", "value": "18,900"}]},
        {"specs": [{"name": "Delivery", "value": "15 days"}]},
    ],
)
def test_commercial_text_without_a_currency_is_removed(over):
    p, removed = clean(product(**({"summary": None, "specs": []} | over)))
    assert removed and p.summary is None and p.specs == []


def test_real_facts_are_not_taken_for_commercial_data():
    names = ("Oxygen delivery", "Delivery pressure", "Delivery rate")
    p = product(summary="Low-cost ultrasound.", specs=[{"name": n, "value": "5 L/min"} for n in names])
    assert clean(p) == (p, [])
    for rows in build().values():
        for row in rows:
            assert clean(ProductSheet.model_validate(row["expected"]))[1] == [], row["id"]


@pytest.mark.parametrize(
    ("over", "problem"),
    [
        ({"name": "Altoscan 1 USD 900"}, "price in the name"),
        ({"sku": None}, "missing sku"),
        ({"sku": "a b"}, "sku: use"),
        ({"sku": "vm-us-210"}, "already exists"),
        ({"name": " "}, "missing name"),
        ({"category": None}, "missing category"),
        ({"manufacturer": "=HYPERLINK()"}, "formula"),
    ],
)
def test_unsafe_drafts_go_to_review(tmp_path, over, problem):
    report = write_drafts([Result("a", product=product(**over))], tmp_path / "d", {"VM-US-210"})
    assert report.drafted == [] and problem in report.review[0]["problems"][0]
    assert not (tmp_path / "d" / "products.csv").exists()


def test_same_sku_twice_goes_to_review(tmp_path):
    results = [Result("a", product=product()), Result("b", product=product(name="Other"))]
    report = write_drafts(results, tmp_path / "d", set())
    assert report.drafted == ["AB-US-1"] and report.review[0]["source"] == "b"


def test_reviewed_file_can_be_drafted(tmp_path):
    write_drafts([Result("a", product=product(sku=None))], tmp_path / "d", set())
    review = tmp_path / "d" / REVIEW_FILE
    review.write_text(review.read_text().replace('"sku": null', '"sku": "AB-US-9"'))
    assert write_drafts(read_reviewed(review), tmp_path / "d2", set()).drafted == ["AB-US-9"]


def test_a_duplicate_does_not_pass_on_a_later_run(tmp_path):
    two = [Result("a.txt", product=product()), Result("b.txt", product=product(name="Other"))]
    write_drafts(two, tmp_path / "d1", set())
    for before, after in (("d1", "d2"), ("d2", "d3")):  # unchanged review file, twice
        review = tmp_path / before / REVIEW_FILE
        report = write_drafts(read_reviewed(review), tmp_path / after, set(), drafted_before(review))
        assert report.drafted == [] and "already exists" in report.review[0]["problems"][0]


def test_a_draft_names_its_sheet_but_the_catalog_does_not(tmp_path):
    write_drafts([Result("mail/a.txt", product=product())], tmp_path / "d", set())
    assert "source: mail/a.txt\n" in (tmp_path / "d/docs/en/AB-US-1.md").read_text()
    assert "AB-US-1,mail/a.txt,d" in (tmp_path / "d/sources.csv").read_text()
    store = MemoryCatalog(get_embedder("hash"))
    assert load_catalog(tmp_path / "d", store).rejects == []
    assert "mail/a.txt" not in str(vars(store))


def test_existing_folder_is_never_overwritten(tmp_path):
    (tmp_path / "mine.txt").write_text("x")
    with pytest.raises(FileExistsError):
        write_drafts([Result("a", product=product())], tmp_path, set())


# --- CLI ---


@pytest.fixture
def sheets(tmp_path):
    folder = tmp_path / "sheets"
    folder.mkdir()
    (folder / "ok.txt").write_text("good sheet")
    return folder


def use_model(monkeypatch, answer):
    async def fake(_args, sheets):
        return [answer(i) for i, _ in sheets]

    monkeypatch.setattr(cli, "run_model", fake)


def test_cli_exit_codes(tmp_path, sheets, monkeypatch, capsys):
    use_model(monkeypatch, lambda i: Result(i, product=product()))
    assert cli.main([str(sheets), "--out", str(tmp_path / "a")]) == 0
    assert "drafted=1 needs_review=0" in capsys.readouterr().out
    assert cli.main([str(sheets), "--out", str(tmp_path / "a")]) == 2  # not empty any more
    use_model(monkeypatch, lambda i: Result(i, error="timeout"))
    assert cli.main([str(sheets), "--out", str(tmp_path / "b")]) == 1
    assert cli.main([str(tmp_path / "nope"), "--out", str(tmp_path / "c")]) == 2


def test_cli_protects_catalog_skus(tmp_path, sheets, monkeypatch):
    use_model(monkeypatch, lambda i: Result(i, product=product(sku="VM-US-210")))
    assert cli.main([str(sheets), "--out", str(tmp_path / "a"), "--catalog", str(DEMO)]) == 1


def test_cli_stops_on_server_error(tmp_path, sheets, monkeypatch, capsys):
    async def down(_args, _sheets):
        raise ServerError("cannot reach the model server")

    monkeypatch.setattr(cli, "run_model", down)
    assert cli.main([str(sheets), "--out", str(tmp_path / "a")]) == 2
    assert "cannot reach" in capsys.readouterr().err
    assert not (tmp_path / "a").exists()


def test_default_model_is_the_chat_model():
    assert get_settings().extract_model == "" and get_settings().extract_prompt == "fewshot"


def test_cli_files_it_cannot_read_go_to_review(tmp_path, sheets, monkeypatch, capsys):
    pypdf = pytest.importorskip("pypdf")
    scan = pypdf.PdfWriter()
    scan.add_blank_page(200, 200)
    scan.write(sheets / "scan.pdf")
    (sheets / "photo.png").write_bytes(b"x")
    (sheets / ".DS_Store").write_bytes(b"x")
    sent = []
    use_model(monkeypatch, lambda i: sent.append(i) or Result(i, product=product()))
    assert cli.main([str(sheets), "--out", str(tmp_path / "a")]) == 1
    out = capsys.readouterr().out
    assert sent == ["ok.txt"] and "drafted=1 needs_review=2" in out
    assert "scan.pdf: no text in the PDF" in out and "photo.png: file type .png" in out


@pytest.mark.parametrize(
    ("pages", "error"),
    [
        (["Altoscan 1 portable ultrasound", "Battery 2.5 h, weight 4.8 kg"], None),
        (["Altoscan 1 portable ultrasound", "", "Page 3"], "no text on page 2, 3 of 3"),
        (["", ""], "no text in the PDF"),
    ],
)
def test_every_pdf_page_needs_text(tmp_path, monkeypatch, pages, error):
    text = "\n\n".join(f"## Page {i}\n\n{t}" for i, t in enumerate(pages, 1))  # as parse_doc writes it
    monkeypatch.setattr(cli, "parse_doc", lambda f, root: Doc(f.name, "t", text, "internal"))
    (tmp_path / "a.pdf").write_bytes(b"x")
    sheets, failed = cli.read_sheets(tmp_path)
    assert (len(sheets), len(failed)) == ((1, 0) if error is None else (0, 1))
    assert error is None or error in failed[0].error


def test_cli_checks_a_review_file_against_the_first_drafts(tmp_path, sheets, monkeypatch, capsys):
    (sheets / "same.txt").write_text("same code")
    use_model(monkeypatch, lambda i: Result(i, product=product()))
    assert cli.main([str(sheets), "--out", str(tmp_path / "a")]) == 1
    assert cli.main([str(tmp_path / "a" / REVIEW_FILE), "--out", str(tmp_path / "b")]) == 1
    assert "already exists" in capsys.readouterr().out
    assert not (tmp_path / "b" / "products.csv").exists()
