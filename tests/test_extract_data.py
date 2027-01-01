"""Synthetic sheets and the scorer."""

import copy

import pytest

from eval.run_extract import summarize
from extract.client import Result
from extract.prompts import EXAMPLES
from extract.schema import CATEGORIES, ProductSheet
from extract.score import Score, norm_value, score_one
from factory.lora.catalog_data import SIZES, UNSEEN_LAYOUTS, build, check_leaks
from factory.lora.catalog_terms import KINDS, UNIT_EN, UNIT_ES


@pytest.fixture(scope="module")
def data():
    return build()


def test_sizes_seed_and_coverage(data):
    assert {k: len(v) for k, v in data.items()} == SIZES
    assert build() == data
    assert build(seed=8)["test"] != data["test"]
    assert {k.category for k in KINDS} == set(CATEGORIES)
    for rows in data.values():
        assert {r["expected"]["category"] for r in rows} == {*CATEGORIES, "other"}
        assert {r["lang"] for r in rows} == {"en", "es"}


def test_no_leaks(data):
    assert check_leaks(data) == []
    bad = copy.deepcopy(data)
    bad["train"][0] = bad["test"][0]
    assert check_leaks(bad)


def test_prompt_examples_are_not_in_the_data(data):
    names = {r["expected"]["name"] for rows in data.values() for r in rows}
    assert not names & {a["name"] for _, a in EXAMPLES}


def test_facts_are_in_the_sheet_and_answers_score_100(data):
    total = Score()
    for r in data["train"] + data["val"] + data["test"]:
        for f in ("name", "sku", "manufacturer"):
            assert r["expected"][f] is None or r["expected"][f] in r["sheet"]
        assert not any(w in str(r["expected"]) for w in ("USD", "example.com"))
        total.add(score_one(ProductSheet.model_validate(r["expected"]), r["expected"], r["accept"]))
    d = total.as_dict()
    assert (d["valid_json"], d["field_score"], d["invented"], d["summary_f1"]) == (100, 100, 0, 100)


def test_every_unit_spelling_is_understood():
    for table in (UNIT_EN, UNIT_ES):
        for unit, spellings in table.items():
            for s in spellings:
                assert norm_value(f"4{s}") == norm_value(f"4 {unit}"), s


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("4,8 kgs", "4.8 kg", True),
        ("850 g", "0.85 kg", True),
        ("150 min", "2.5 h", True),
        ("4,000 rpm", "4000 RPM", True),
        ("0.5-5 L/min", "0.5 a 5 lpm", True),
        ("4.8 kg", "4.9 kg", False),
        ("4.8 kg", "4.8 g", False),
        ("24 months", "24 h", False),
        ("85 degrees C", "85 °C", True),
        ("0-80°", "0 to 80 degrees", True),
        ("2 yrs", "2 years", True),
        ("60 cm x 45 cm", "60 x 45 cm", True),
        ("60 cm x 45 mm", "60 x 45 cm", False),
        ("300 lbs", "300 lb", True),
        ("steel", "aluminum", False),
    ],
)
def test_values(a, b, same):
    assert (norm_value(a) == norm_value(b)) is same


EXPECTED = {
    "sku": None,
    "name": "Altoscan 1",
    "manufacturer": "Belmarix",
    "category": "ultrasound",
    "summary": None,
    "specs": [{"name": "Battery", "value": "2.5 h"}, {"name": "Weight", "value": "4.8 kg"}],
}


def scored(**over) -> Score:
    accept = {"Battery": {"names": ["Autonomía"]}}
    return score_one(ProductSheet.model_validate(EXPECTED | over), EXPECTED, accept)


def test_scorer_cases():
    assert (scored().correct, scored().expected, scored().invented) == (6, 6, 0)
    made_up = scored(sku="X-1", summary="Nice")
    assert (made_up.correct, made_up.invented) == (5, 2)
    battery, weight = EXPECTED["specs"]
    wrong = scored(specs=[battery, {"name": "Weight", "value": "5 kg"}])
    assert (wrong.correct, wrong.invented) == (5, 0)
    extra = scored(specs=[battery, weight, {"name": "Noise", "value": "40 dB"}])
    assert (extra.correct, extra.invented) == (6, 1)
    missing = scored(specs=[battery])
    assert (missing.correct, missing.invented) == (5, 0)
    other = [{"name": "autonomia", "value": "2,5 hrs"}, {"name": "Unit weight", "value": "4800 g"}]
    other_names = scored(specs=other)
    assert (other_names.correct, other_names.invented) == (6, 0)


def test_invalid_answer_scores_zero():
    s = score_one(None, EXPECTED).as_dict()
    assert s["valid_json"] == 0 and s["field_score"] == 0


def test_summary_groups(data):
    rows = data["test"]
    results = [Result(r["id"], product=ProductSheet.model_validate(r["expected"])) for r in rows]
    out = summarize(rows, results)
    unseen = sum(r["layout"] in UNSEEN_LAYOUTS for r in rows)
    assert out["unseen layouts"]["records"] == unseen >= 40
    assert list(out["all"].values()) == [100, 100, 100, 0, 100]
