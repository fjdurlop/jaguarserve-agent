import json

import pytest

from eval.keep_rule import main


def summary(fields, invented, speed):
    groups = {"unseen layouts": {"field_score": fields}, "all": {"field_score": fields, "invented": invented}}
    return {"groups": groups, "sheets_per_s": speed}


@pytest.mark.parametrize(
    ("clean", "scans", "ai", "code"),
    [
        ((97.4, 2.2, 3.26), (92.7, 2.9, 3.42), (90.9, 5.2, 3.56), 0),  # exactly on every limit
        ((97.3, 2.2, 3.26), (92.7, 2.9, 3.42), (99, 0, 9), 1),
        ((97.4, 2.3, 3.26), (92.7, 2.9, 3.42), (99, 0, 9), 1),
        ((97.4, 2.2, 3.25), (92.7, 2.9, 3.42), (99, 0, 9), 1),
        ((99.0, 0.0, 9.00), (99.0, 0.0, 9.00), (84.3, 12.7, 4.17), 1),  # good on generated sheets only
    ],
)
def test_keep_rule(tmp_path, capsys, clean, scans, ai, code):
    files = {
        "14b-fewshot-test": (98.4, 2.2, 1.63),
        "14b-fewshot-test_scan": (93.7, 2.9, 1.71),
        "catalog-short-test": clean,
        "catalog-short-test_scan": scans,
        "14b-fewshot-hard_sheets_2": (91.9, 5.2, 1.78),
        "catalog-short-hard_sheets_2": ai,
    }
    for name, values in files.items():
        (tmp_path / f"{name}.summary.json").write_text(json.dumps(summary(*values)))
    assert main([str(tmp_path)]) == code
    assert ("DO NOT KEEP" in capsys.readouterr().out) == bool(code)
