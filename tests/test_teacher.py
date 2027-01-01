"""Training sheets made by the big model: what is kept, and what never mixes with the test."""

import random
from pathlib import Path

import pytest

from extract.client import Result
from extract.schema import ProductSheet
from extract.score import score_one
from factory.lora import real_data, teacher

SHEET = "Bomba Ravina 3 de Solvara, ref. SV-3. Flujo 1,500 mL/h, peso 2,4 kg. Dura 5 h"


def product(**change):
    base = {
        "sku": "SV-3",
        "name": "Ravina 3",
        "manufacturer": "Solvara",
        "category": "infusion pump",
        "summary": None,
        "specs": [{"name": "Max flow", "value": "1500 mL/h"}, {"name": "Weight", "value": "2.4 kg"}],
    }
    return ProductSheet.model_validate(base | change)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, None),
        ({"name": None}, "no name"),
        ({"manufacturer": "Solvar"}, "manufacturer is not in the sheet"),
        ({"sku": "SV-4"}, "sku is not in the sheet"),
        ({"specs": []}, "no specs"),
        ({"specs": [{"name": "Weight", "value": "2.5 kg"}]}, "a number is not in the sheet"),
        ({"specs": [{"name": "Weight", "value": "2.4 kg"}] * 2}, "the same spec twice"),
    ],
)
def test_problem(change, reason):
    assert teacher.problem(product(**change), SHEET) == reason


def test_choose_keeps_only_answers_that_agree():
    rows = [{"id": str(i), "lang": "es", "layout": "written", "sheet": f"{SHEET} {i}"} for i in range(4)]
    rows.append(rows[0] | {"id": "again"})
    same, other = Result("x", product=product()), Result("x", product=product(category="syringe pump"))
    kept, why = teacher.choose(rows, [same] * 5, [same, other, Result("x", error="timeout"), same, same])
    assert [r["id"] for r in kept] == ["0", "3"]
    assert why == {"two different answers": 1, "no valid answer": 1, "same sheet twice": 1}


def test_true_maker_and_code_win_over_the_model():
    row = {"id": "r", "lang": "en", "layout": "real", "sheet": SHEET}
    row["known"] = {"sku": "SV-3", "manufacturer": "Solvara"}
    wrong = Result("r", product=product(manufacturer=None, sku="3", name=None))
    kept, _ = teacher.choose([row], [wrong], [wrong])
    assert (kept[0]["expected"]["manufacturer"], kept[0]["expected"]["sku"]) == ("Solvara", "SV-3")
    assert set(kept[0]) == {"id", "lang", "layout", "sheet", "expected", "accept"}


def test_polish():
    specs = [
        {"name": "Size (LxW)", "value": "3 x 4 cm"},
        {"name": "Weight", "value": "2 kg (to be confirmed)"},
    ]
    long = "A pump for clinics. It weighs 2 kg and it has many other things."
    answer = product(sku=None, name="Ravina&#8482; 3", summary=long, specs=specs).model_dump()
    rows = [
        {"id": f"w{i}", "lang": "es", "layout": "written", "sheet": "Ravina&#8482; 3\nx"} for i in range(200)
    ]
    got = [teacher.polish(r | {"expected": answer, "accept": {}}) for r in rows]
    first = got[0]["expected"]
    assert first["specs"] == [{"name": "Size", "value": "3 x 4 cm"}]
    assert (first["name"], first["summary"]) == ("Ravina™ 3", "A pump for clinics.")
    coded = [r for r in got if r["expected"]["sku"]]
    assert 80 < len(coded) < 140 and all(r["expected"]["sku"] in r["sheet"] for r in coded)
    only_open = rows[0] | {"expected": answer | {"specs": specs[1:]}, "accept": {}}
    assert teacher.polish(only_open) is None


def test_requests_are_varied_and_repeatable():
    a, b = (teacher.requests(300, ["Cast cutter", "Hearing aid"], random.Random(1)) for _ in range(2))
    assert a == b
    assert len({r["prompt"] for r in a}) > 290
    assert 100 < sum(r["lang"] == "es" for r in a) < 200


def record(maker, n, **change):
    return {
        "company_name": maker,
        "catalog_number": f"C-{n}",
        "brand_name": "Zentra",
        "device_description": f"{'word ' * n}table with a steel frame, 120 cm wide, holds 200 kg, grey",
    } | change


def test_pool_and_test_share_no_maker():
    records = [record(f"Maker {m}", n) for m in range(40) for n in range(1, 20)]
    pool, test = real_data.pick(records, random.Random(1))
    makers = [{r["known"]["manufacturer"] for r in rows} for rows in (pool, test)]
    assert not makers[0] & makers[1] and len(makers[1]) == len(test) > 3
    assert len(pool) == real_data.MAX_PER_MAKER * len(makers[0])


@pytest.mark.parametrize("brand", ["N/A", "Maker", "C-4"])
def test_a_brand_that_says_nothing_is_left_out(brand):
    for seed in range(12):
        row = real_data.sheet(record("Maker Inc", 4, brand_name=brand), random.Random(seed))
        assert "N/A" not in row["sheet"] and "Product:" not in row["sheet"] and "|  |" not in row["sheet"]
        assert "Maker Inc" in row["sheet"] and "C-4" in row["sheet"]


def test_optional_values_and_other_names():
    want = product().model_dump()
    accept = {"name": {"values": ["Bomba Ravina 3"]}, "optional": ["5 h"], "any_summary": True}
    extra = [{"name": "Battery", "value": "5 h"}, {"name": "Color", "value": "red"}]
    got = product(name="Bomba Ravina 3", summary="A pump.", specs=want["specs"] + extra)
    s = score_one(got, want, accept)
    assert (s.correct, s.expected, s.invented, s.returned) == (6, 6, 1, 7)


def test_no_test_maker_is_in_the_pool():
    pool = Path("data/lora/real/pool.jsonl")
    if not pool.exists():
        pytest.skip("run factory.lora.real_data first")
    learned = {r["known"]["manufacturer"] for r in teacher.load(pool)}
    rows = teacher.load(Path("eval/hard_sheets_3.jsonl"))
    assert not learned & {r["expected"]["manufacturer"] for r in rows}
