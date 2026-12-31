"""The LoRA go / no-go rule, and the whole check against a fake server."""

import json
from types import SimpleNamespace

import pytest

from eval import check_lora
from eval.check_lora import PROMPTS, verdict

BASE = [f"answer {i}" for i in range(5)]
OTHER = [f"poker {i}" for i in range(5)]


def passed(*args):
    return [ok for ok, _ in verdict(*args)]


def test_working_adapter():
    assert passed(BASE, BASE, BASE, OTHER) == [True, True, True]
    assert passed(BASE, ["rounding", *BASE[1:]], BASE, OTHER)[2]  # one difference is allowed


def test_adapter_that_is_ignored_or_only_noise():
    assert passed(BASE, BASE, BASE, BASE)[1] is False
    noisy = ["x", *BASE[1:]]
    assert passed(BASE, BASE, noisy, noisy)[1] is False


def test_adapter_that_breaks_something():
    assert passed(BASE, OTHER, OTHER, BASE)[2] is False  # the base model changed
    assert passed(BASE, BASE, BASE, ["", *OTHER[1:]])[0] is False


@pytest.mark.parametrize(("models", "code"), [(["base", "test"], 0), (["base"], 1)])
def test_command(tmp_path, monkeypatch, models, code):
    def create(model, messages, **_):
        text = f"{model}: {messages[0]['content']}"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        models=SimpleNamespace(list=lambda: [SimpleNamespace(id=m) for m in models]),
    )
    monkeypatch.setattr(check_lora, "OpenAI", lambda **_: client)
    saved = tmp_path / "base.json"
    assert check_lora.main(["--model", "base", "--save", str(saved)]) == 0
    assert len(json.loads(saved.read_text())) == len(PROMPTS)
    assert check_lora.main(["--model", "base", "--compare", str(saved)]) == code
