"""Scans: the OCR step, `extract` on pictures and scanned PDFs, and the synthetic scans."""

import shutil

import pytest

import extract.__main__ as cli
from extract import ocr
from extract.ocr import OcrError, Page, _page, doubt, fix_dollars, join
from factory.lora import scans
from factory.lora.catalog_data import build
from ingest.parsers import Doc

SHEET = "Producto = Rivago S120\nCódigo = UL-BE-S120\nPeso neto = 8.4 kg\n"
SHEET += "Almacenamiento = 24 GB\nGarantía = 36 meses"
needs_ocr = pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract is not installed")
needs_fonts = pytest.mark.skipif(
    not all((scans.FONT_DIR / f).exists() for f in scans.FONTS), reason="fonts are not installed"
)


def test_lines_and_confidence():
    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    words = [(1, "-1", ""), (1, "90", "Weight"), (1, "60", "4.8"), (2, "30", '"kg')]
    tsv = head + "".join(f"5\t1\t1\t1\t{ln}\t1\t0\t0\t0\t0\t{c}\t{w}\n" for ln, c, w in words)
    page = _page(tsv)
    assert page.text == 'Weight 4.8\n"kg'
    assert page.confidence == pytest.approx((90 * 6 + 60 * 3 + 30 * 3) / 12)
    assert _page(head) == Page("", 0.0)
    assert join([Page("a", 95), Page("b", 40)]) == Page("a\n\nb", 40)


@pytest.mark.parametrize(
    ("read", "fixed", "doubtful"),
    [
        ("Selvoscan $560\nCode SE-MX-S560", "Selvoscan S560\nCode SE-MX-S560", False),
        ("Selvoscan $560\nCode SE-MX-$560", "Selvoscan S560\nCode SE-MX-S560", False),
        ("Selvoscan $560", "Selvoscan $560", True),  # nothing proves it: a person decides
        ("Price $560\nCode SE-MX-S100", "Price $560\nCode SE-MX-S100", False),
        ("Selvoscan 100\nMSRP: $560.00", "Selvoscan 100\nMSRP: $560.00", False),
    ],
)
def test_model_number_read_as_a_price(read, fixed, doubtful):
    assert fix_dollars(read) == fixed
    assert bool(doubt(Page(fixed, 95))) == doubtful


def pdf_text(*pages):
    return "\n\n".join(f"## Page {i}\n\n{t}" for i, t in enumerate(pages, 1))  # as parse_doc writes it


@pytest.mark.parametrize(
    ("pages", "confidence", "scanned", "sent"),
    [
        (["Altoscan 1 portable ultrasound", "Battery 2.5 h, weight 4.8 kg"], 0, None, True),
        (["Altoscan 1 portable ultrasound", "", "Page 3"], 90, [2, 3], True),
        (["Altoscan 1 portable ultrasound", ""], 30, [2], False),
    ],
)
def test_only_pdf_pages_without_text_are_scanned(tmp_path, monkeypatch, pages, confidence, scanned, sent):
    asked = []

    def fake(path, numbers):
        asked.append(numbers)
        return {n: Page(f"scanned page {n}", confidence) for n in numbers}

    monkeypatch.setattr(cli, "parse_doc", lambda f, root: Doc(f.name, "t", pdf_text(*pages), "internal"))
    monkeypatch.setattr(cli, "read_pdf_pages", fake)
    (tmp_path / "a.pdf").write_bytes(b"x")
    sheets, failed = cli.read_sheets(tmp_path)
    assert asked == ([scanned] if scanned else [])
    assert (len(sheets), len(failed)) == ((1, 0) if sent else (0, 1))
    text = sheets[0][1] if sent else failed[0].raw
    assert "Altoscan 1" in text and all(f"scanned page {n}" in text for n in scanned or [])
    assert sent or "not clear enough (confidence 30 of 100)" in failed[0].error


@pytest.mark.parametrize(
    ("exc", "error"),
    [(OcrError("a scan, and tesseract is not installed"), "tesseract"), (ImportError(), "extra")],
)
def test_missing_ocr_does_not_stop_the_batch(tmp_path, monkeypatch, exc, error):
    def fail(path):
        raise exc

    monkeypatch.setattr(cli, "read_picture", fail)
    (tmp_path / "a.jpg").write_bytes(b"x")
    (tmp_path / "b.txt").write_text("Altoscan 1")
    sheets, failed = cli.read_sheets(tmp_path)
    assert [s[0] for s in sheets] == ["b.txt"] and error in failed[0].error


def test_tesseract_not_installed(monkeypatch):
    image = pytest.importorskip("PIL.Image").new("L", (50, 50), 255)
    monkeypatch.setattr(ocr.shutil, "which", lambda _: None)
    with pytest.raises(OcrError, match="not installed"):
        ocr.read_image(image)


@needs_ocr
@needs_fonts
def test_real_scans_as_picture_and_pdf(tmp_path):
    pytest.importorskip("pypdfium2")
    pytest.importorskip("pypdf")
    good, bad = scans.render(SHEET, "light", "a"), scans.render(SHEET, "light", "a")
    good.save(tmp_path / "a.png")
    good.convert("RGB").save(tmp_path / "b.pdf", resolution=200)
    bad.resize((bad.width // 5, bad.height // 5)).resize(bad.size).save(tmp_path / "c.png")
    sheets, failed = cli.read_sheets(tmp_path)
    assert [s[0] for s in sheets] == ["a.png", "b.pdf"] and [f.id for f in failed] == ["c.png"]
    for _, text in sheets:
        assert all(x in text for x in ("Código", "UL-BE-S120", "8.4 kg", "24 GB", "36 meses"))


@needs_fonts
def test_render_is_repeatable():
    pytest.importorskip("PIL")
    one, two, other = (scans.render(SHEET, "heavy", s).tobytes() for s in ("a", "a", "b"))
    assert one == two != other
    scans.render("x" * 400 + "\n\n" + "word " * 200, "light", "a")  # long lines wrap


def test_cer():
    assert scans.cer("abcd", "abcd") == 0
    assert scans.cer("ab  cd\n", "ab cd") == 0
    assert scans.cer("4.8 kg", "48 kg") == pytest.approx(1 / 6)


def test_facts_notice_a_lost_number():
    row = build()["test"][0]
    assert all(ok for _, ok in scans.facts(row))
    lost = row | {"sheet": "".join("?" if c.isdigit() else c for c in row["sheet"])}
    assert not any(ok for kind, ok in scans.facts(lost) if kind in ("number", "sku"))
