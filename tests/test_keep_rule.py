import json

import pytest

from eval.keep_rule import main


def summary(fields, invented, speed):
    groups = {"unseen layouts": {"field_score": fields}, "all": {"invented": invented}}
    return {"groups": groups, "sheets_per_s": speed}


@pytest.mark.parametrize(
    ("clean", "scans", "code"),
    [
        ((97.4, 2.2, 3.26), (92.7, 2.9, 3.42), 0),  # exactly on every limit
        ((97.3, 2.2, 3.26), (92.7, 2.9, 3.42), 1),
        ((97.4, 2.3, 3.26), (92.7, 2.9, 3.42), 1),
        ((97.4, 2.2, 3.25), (92.7, 2.9, 3.42), 1),
        ((99.0, 0.0, 9.00), (92.0, 0.0, 9.00), 1),  # good on clean sheets only
    ],
)
def test_keep_rule(tmp_path, capsys, clean, scans, code):
    files = {
        "14b-fewshot-test": (98.4, 2.2, 1.63),
        "14b-fewshot-test_scan": (93.7, 2.9, 1.71),
        "catalog-short-test": clean,
        "catalog-short-test_scan": scans,
    }
    for name, values in files.items():
        (tmp_path / f"{name}.summary.json").write_text(json.dumps(summary(*values)))
    assert main([str(tmp_path)]) == code
    assert ("DO NOT KEEP" in capsys.readouterr().out) == bool(code)
