"""The training script. The test with a model needs torch and peft, which this project does not install."""

import argparse
import json
import random

import pytest

from extract.schema import ProductSheet
from factory.lora.catalog_data import build
from factory.lora.train import IGNORE, batches, encode, rate, train


class CharTokenizer:
    """One token per character, and a chat template like the real one."""

    def apply_chat_template(self, messages, tokenize, add_generation_prompt, enable_thinking):
        assert not tokenize and add_generation_prompt and not enable_thinking
        return "".join(f"<{m['role']}>{m['content']}" for m in messages) + "<assistant>"

    def __call__(self, text, add_special_tokens):
        assert not add_special_tokens
        return {"input_ids": [ord(c) for c in text]}


@pytest.fixture(scope="module")
def data():
    return build()


def test_only_the_answer_is_learned(data):
    row = data["train"][0]
    x = encode(CharTokenizer(), row)
    learned = "".join(chr(t) for t in x["labels"] if t != IGNORE)
    assert learned.endswith("<|im_end|>")
    assert json.loads(learned.removesuffix("<|im_end|>")) == row["expected"]
    text = "".join(map(chr, x["input_ids"]))
    assert row["sheet"] in text and text.endswith("<assistant>" + learned)
    start, end = x["category"]
    assert text[start:end] == row["expected"]["category"]
    with pytest.raises(ValueError, match="more than 50"):
        encode(CharTokenizer(), row, max_tokens=50)


def test_answers_have_the_keys_in_the_order_the_server_forces(data):
    for row in data["train"] + data["val"]:
        assert list(row["expected"]) == list(ProductSheet.model_fields)


def test_batches_use_every_row_once_and_start_with_the_longest():
    rows = [{"input_ids": [0] * n, "n": n} for n in range(1, 24)]
    got = batches(rows, 4, random.Random(1), longest_first=True)
    assert sorted(r["n"] for b in got for r in b) == list(range(1, 24))
    assert {r["n"] for r in got[0]} == {20, 21, 22, 23}
    assert got == batches(rows, 4, random.Random(1), longest_first=True)


def test_learning_rate_goes_up_then_down():
    lr = [rate(s, 100, 1.0) for s in range(100)]
    assert lr[0] == pytest.approx(0.2) and max(lr) == 1.0 and lr.index(1.0) in (4, 5) and lr[-1] < 0.01


def test_a_tiny_model_learns_and_the_adapter_loads_again(tmp_path):
    torch = pytest.importorskip("torch")
    peft = pytest.importorskip("peft")
    from transformers import Qwen3Config, Qwen3ForCausalLM

    def tiny():
        torch.manual_seed(0)
        size = {"hidden_size": 32, "intermediate_size": 64, "num_hidden_layers": 2, "num_attention_heads": 4}
        size["initializer_range"] = 0.3  # the frozen output layer must be able to give a clear answer
        return Qwen3ForCausalLM(Qwen3Config(vocab_size=64, num_key_value_heads=2, head_dim=8, **size))

    rows = [
        {
            "input_ids": [5, 6, 7 + i % 3, 20, 21, 22],
            "labels": [IGNORE] * 3 + [20, 21, 22],
            "category": (4, 5),
        }
        for i in range(24)
    ]
    args = argparse.Namespace(rank=4, lr=2e-2, epochs=4, batch=4, max_steps=0)
    before = {k: v.clone() for k, v in tiny().state_dict().items()}
    report = train(tiny(), rows, rows[:6], 0, tmp_path / "a", args)
    losses = [h["val_loss"] for h in report["history"]]
    assert report["best_val_loss"] == min(losses[1:]) < losses[0] / 2
    assert (report["history"][0]["val_category"], report["history"][-1]["val_category"]) == (0, 1)
    config = json.loads((tmp_path / "a" / "adapter_config.json").read_text())
    assert (config["r"], config["lora_alpha"], len(config["target_modules"])) == (4, 8, 7)

    base = tiny()
    assert all(torch.equal(v, before[k]) for k, v in base.state_dict().items())
    loaded = peft.PeftModel.from_pretrained(base, tmp_path / "a").eval()
    x = torch.tensor([rows[0]["input_ids"]])
    with torch.no_grad():
        loss = loaded(input_ids=x, labels=torch.tensor([rows[0]["labels"]])).loss.item()
    assert loss < losses[0] / 2


def test_pieces_add_up_to_the_batch():
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")

    from factory.lora.train import answer_tokens, collate, pieces

    rows = [
        {"input_ids": list(range(1, n + 1)), "labels": [IGNORE] * (n - k) + list(range(n - k + 1, n + 1))}
        for n, k in ((5, 2), (30, 9), (12, 3), (7, 6), (29, 4))
    ]
    parts = pieces(rows, 60)
    assert sorted(len(r["input_ids"]) for p in parts for r in p) == [5, 7, 12, 29, 30]
    assert len(parts) > 1 and all(len(p) * len(p[0]["input_ids"]) <= 60 for p in parts)
    torch.manual_seed(0)
    small = {"hidden_size": 16, "intermediate_size": 16, "num_hidden_layers": 1}
    heads = {"num_attention_heads": 2, "num_key_value_heads": 2, "head_dim": 8}
    model = transformers.Qwen3ForCausalLM(transformers.Qwen3Config(vocab_size=64, **small, **heads)).eval()

    def grads(groups):
        model.zero_grad()
        total = sum(answer_tokens(g) for g in groups)
        for g in groups:
            (model(**collate(g, 0, "cpu")).loss * answer_tokens(g) / total).backward()
        return torch.cat([p.grad.flatten() for p in model.parameters()])

    assert torch.allclose(grads([rows]), grads(parts), atol=1e-5)
