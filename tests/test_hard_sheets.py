"""The AI-written sheets, and the check for products that fit no category."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from eval import check_category
from eval.run_extract import summarize
from extract.client import Result
from extract.schema import CATEGORIES, ProductSheet
from extract.score import score_one
from factory.lora.catalog_data import build
from factory.lora.catalog_terms import OTHERS

FILES = {
    "eval/hard_sheets.jsonl": (30, 10),
    "eval/hard_sheets_2.jsonl": (32, 12),
    "eval/hard_sheets_3.jsonl": (38, 28),
}


def load(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines()]


ROWS = [r for path in FILES for r in load(path)]


def test_answers_are_valid_and_score_100():
    assert len({r["id"] for r in ROWS}) == len(ROWS)
    for path, (size, other) in FILES.items():
        got = [r["expected"]["category"] for r in load(path)]
        assert (len(got), got.count("other"), set(got) <= {*CATEGORIES, "other"}) == (size, other, True)
    for r in ROWS:
        s = score_one(ProductSheet.model_validate(r["expected"]), r["expected"], r["accept"])
        assert (s.correct, s.invented) == (s.expected, 0), r["id"]
        for f in ("sku", "manufacturer"):
            assert r["expected"][f] is None or r["expected"][f] in r["sheet"], r["id"]


def test_nothing_is_shared_with_the_generated_sheets():
    made = [r["expected"] for rows in build().values() for r in rows]
    for f in ("name", "manufacturer", "summary"):
        assert not {r["expected"][f] for r in ROWS} & {e[f] for e in made} - {None}
    old = [r for r in ROWS if r["id"].startswith("ai")]  # real texts may be about the same kinds of product
    text = "\n".join(r["sheet"].lower() for r in old if r["expected"]["category"] == "other")
    trained = [n.lower() for k in OTHERS["train"] for n in k.nouns_en + k.nouns_es]
    assert not [n for n in trained if n in text]


def test_scores_have_their_own_groups():
    got = [Result(r["id"], product=ProductSheet.model_validate(r["expected"])) for r in ROWS]
    groups = summarize(ROWS, got)
    assert groups["no category"]["records"] == 50
    assert "seen layouts" not in groups and "unseen layouts" not in groups


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('{"category": "other"}', "other"),
        ('{"category": "ecg"}', "ecg"),
        ("{}", "not JSON"),
        ("[1]", "not JSON"),
    ],
)
def test_read_category(text, want):
    assert check_category.read_category(text) == want


def test_check_shows_when_the_schema_is_the_problem(monkeypatch, capsys):
    async def create(**kw):
        text = '{"category": "stretcher"}' if "response_format" in kw else '{"category": "other"}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(check_category, "AsyncOpenAI", lambda **_: client)
    monkeypatch.setattr(check_category, "SETS", {"AI-written": "eval/hard_sheets.jsonl"})
    assert check_category.main(["--model", "catalog"]) == 0
    out = capsys.readouterr().out
    assert "forced JSON  right 0 of 10  wrong: stretcher 10" in out and "free         right 10 of 10" in out
