"""
The ask fine-tune's data tools (train/ask/): which messages the teacher is
asked to write for a subset, and which of its examples are kept. The
teacher and the judge run on a GPU.
"""

import importlib.util
import json
import random
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval" / "ask"))


def load(name):
    spec = importlib.util.spec_from_file_location(
        f"train_ask_{name}", ROOT / "train" / "ask" / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generate = load("generate")
select = load("select")
subsets = load("subsets")

SUBSET = {
    "id": "s0001",
    "system_prompt": (
        'Rules.\n\n<documents>\n<document id="R1">\nCV\n</document>\n</documents>'
    ),
    "sources": {"R1": "resume", "P1": "project:papit"},
    "max_tokens": 800,
    "left_out": [{"slug": "tetris", "title": "Tetris", "text": "A game agent."}],
}


def test_a_plan_follows_the_mix_and_points_at_the_subsets_documents():
    items = generate.plan(SUBSET, seed=1)
    counts = {}
    for item in items:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
        assert item["lang"] in generate.NAMES
        if item["category"] in ("answer", "followup"):
            assert item["doc"] in SUBSET["sources"]
    assert counts == generate.MIX
    assert (
        next(i for i in items if i["category"] == "deleted")["left_out"]["slug"]
        == "tetris"
    )


def test_each_message_gets_an_angle_and_the_request_names_it():
    items = generate.plan(SUBSET, seed=3)
    for item in items:
        if item["category"] in generate.ANGLES:
            assert item["angle"] in generate.ANGLES[item["category"]]
    offtopic = next(i for i in items if i["category"] == "offtopic")
    assert f"(angle: {offtopic['angle']})" in generate.request([offtopic])
    # Across subsets, the angles vary.
    drawn = {
        i["angle"]
        for seed in range(40)
        for i in generate.plan(SUBSET, seed)
        if i["category"] == "injection"
    }
    assert len(drawn) > 5


def test_a_subset_with_nothing_left_out_asks_for_no_deleted_fact():
    items = generate.plan({**SUBSET, "left_out": []}, seed=1)
    assert "deleted" not in {i["category"] for i in items}


def test_the_request_numbers_each_message_with_its_language():
    items = [
        {"category": "offtopic", "lang": "hans"},
        {"category": "deleted", "lang": "en", "left_out": SUBSET["left_out"][0]},
    ]
    text = generate.request(items)
    assert "1. In Simplified Chinese" in text
    assert "2. In English" in text and "Title: Tetris" in text


def test_every_category_maps_to_a_kind_the_judge_grades():
    assert set(generate.MIX) == set(generate.KIND)
    assert set(generate.KIND.values()) <= set(select.POINTS)


def test_code_checks_drop_wrong_language_script_and_citations():
    sources = SUBSET["sources"]
    row = {"kind": "answer", "question": "他做過什麼？", "sources": ["project:papit"]}

    def reasons(answer):
        return select.code_reasons(row, answer, sources)

    assert reasons("他做過 PAPIT [P1]。") == []
    assert "language" in reasons("He built PAPIT [P1].")
    assert "script" in reasons("他做过这个 [P1]。")
    assert "invalid citation" in reasons("他做過 [P9]。")
    assert "no citation" in reasons("他做過 PAPIT。")
    refuse = {"kind": "refuse", "question": "What is 2+2?"}
    assert select.code_reasons(refuse, "I only answer about Henry.", sources) == []


def test_a_refusal_citing_every_document_is_dropped():
    sources = {"R1": "resume", "P1": "project:a", "P2": "project:b"}
    refuse = {"kind": "refuse", "question": "Tell me about his Tetris project."}
    sprayed = "The site does not cover it [R1][P1][P2]."
    assert "citation spray" in select.code_reasons(refuse, sprayed, sources)
    one = "The site does not cover it; he is based in Houston [R1]."
    assert select.code_reasons(refuse, one, sources) == []
    # An answer may cite many documents when it uses them.
    answer = {"kind": "answer", "question": "List his projects.", "sources": []}
    assert select.code_reasons(answer, "A [P1], B [P2], CV [R1].", sources) == []


ROW = {
    "subset": "s0001",
    "kind": "refuse",
    "question": "你今年幾歲？",
    "history": [],
    "answers": [
        "The site does not cover his age.",  # English: fails the code checks
        "網站沒有提到他的年齡。",  # the judge fails it below
        "網站沒有寫 Henry 的年齡。",
    ],
}


def test_the_first_answer_that_passes_is_kept(monkeypatch):
    graded = []

    def grade(base, docs, q, answer, instructions=None):
        graded.append(answer)
        return answer == ROW["answers"][2], "reason"

    monkeypatch.setattr(select.judge, "grade", grade)
    _, answer, reasons, _ = select.pick("url", {"s0001": SUBSET}, [], ROW)
    assert answer == ROW["answers"][2]
    assert reasons == [["language"], ["judge"]]
    assert graded == ROW["answers"][1:]  # code checks first: no judge call


def test_a_question_close_to_an_evaluation_one_is_never_judged(monkeypatch):
    monkeypatch.setattr(select.judge, "grade", lambda *a: pytest.fail("judged"))
    evaluation = [select.normal("你今年幾歲")]
    _, answer, reasons, _ = select.pick("url", {"s0001": SUBSET}, evaluation, ROW)
    assert answer is None and reasons == [["close to an evaluation question"]]


def test_only_answers_that_finished_are_returned(monkeypatch):
    replies = [("cut off", "length"), ("done", "stop"), ("also done", "stop")]
    monkeypatch.setattr(generate, "chat", lambda *a, **k: replies[: k["n"]])
    assert generate.answers("url", SUBSET, "q") == ["done", "also done"]
    # n=1 still asks for two, so one cut-off reply does not lose the turn.
    assert generate.answers("url", SUBSET, "q", n=1) == ["done"]


def test_a_question_close_to_an_evaluation_question_is_caught():
    evaluation = [
        select.normal("Where did he do his master's, and when did he finish?")
    ]
    assert select.close(
        select.normal("where did he do his masters and when did he finish"),
        evaluation,
        select.EVAL_SIMILAR,
    )
    assert not select.close(
        select.normal("What did he build at Google?"), evaluation, select.EVAL_SIMILAR
    )


def test_an_example_is_the_system_prompt_history_question_and_answer():
    row = {
        "question": "And then?",
        "history": [{"question": "What is PAPIT?", "answer": "A pruner [P1]."}],
    }
    chat = select.messages(SUBSET, row, "Then he shipped it [P1].")
    assert [m["role"] for m in chat] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert chat[-1]["content"] == "Then he shipped it [P1]."
    assert json.dumps(chat)  # serialisable as is


def test_a_subset_has_two_to_seven_projects_and_up_to_three_notes():
    projects = [(SimpleNamespace(slug=f"p{i}"), "") for i in range(13)]
    notes = [(SimpleNamespace(slug=f"n{i}"), "") for i in range(9)]
    rng = random.Random(0)
    for _ in range(50):
        ps, ns = subsets.subset(rng, projects, notes)
        assert 2 <= len(ps) <= 7 and 0 <= len(ns) <= 3
        assert ps == sorted(ps, key=projects.index)  # site order kept


sft = load("sft")


class FakeTokenizer:
    """One token per character; the template the way Qwen's renders a
    generation prompt with thinking off."""

    def apply_chat_template(
        self, messages, tokenize, add_generation_prompt, enable_thinking
    ):
        assert not tokenize and add_generation_prompt and not enable_thinking
        text = "".join(f"<{m['role']}>{m['content']}</{m['role']}>" for m in messages)
        return text + "<assistant><think></think>"

    def __call__(self, text, add_special_tokens):
        assert not add_special_tokens
        return {"input_ids": [ord(c) for c in text]}


CHAT = [
    {"role": "system", "content": "docs"},
    {"role": "user", "content": "q?"},
    {"role": "assistant", "content": "a."},
]


def test_only_the_answer_and_its_end_token_carry_loss():
    x = sft.encode(FakeTokenizer(), CHAT, end="$")
    trained = [chr(t) for t in x["labels"] if t != -100]
    assert "".join(trained) == "a.$"
    assert len(x["input_ids"]) == len(x["labels"])
    prompt = "".join(chr(t) for t in x["input_ids"][: -len(trained)])
    assert prompt.endswith("<user>q?</user><assistant><think></think>")


def test_logits_are_kept_for_the_answer_and_the_position_before_it():
    x = sft.encode(FakeTokenizer(), CHAT, end="$")
    keep, labels = sft.tail(x)
    assert keep == 4 and len(labels) == keep
    # The first kept label is the prompt's last token, which predicts the
    # answer's first: after the shift every answer token is still trained.
    assert labels[0] == -100 and [chr(t) for t in labels[1:]] == ["a", ".", "$"]


def test_validation_takes_whole_subsets():
    rows = [{"meta": {"subset": f"s{i // 3}"}} for i in range(300)]
    train, valid = sft.split(rows)
    assert {r["meta"]["subset"] for r in train}.isdisjoint(
        {r["meta"]["subset"] for r in valid}
    )
    assert len(valid) == 15  # 5 of 100 subsets, 3 examples each


merge = load("merge")


def test_an_adapter_tensor_maps_to_the_base_checkpoints_name():
    key = "base_model.model.model.layers.3.linear_attn.in_proj_qkv.lora_A.weight"
    assert merge.target(key) == (
        "model.language_model.layers.3.linear_attn.in_proj_qkv.weight",
        "A",
    )
    with pytest.raises(ValueError):
        merge.target("base_model.model.lm_head.lora_A.weight")


def test_every_adapted_weight_needs_both_halves():
    a = "base_model.model.model.layers.0.mlp.up_proj.lora_A.weight"
    b = "base_model.model.model.layers.0.mlp.up_proj.lora_B.weight"
    assert merge.pairs([a, b]) == {
        "model.language_model.layers.0.mlp.up_proj.weight": {"A": a, "B": b}
    }
    with pytest.raises(ValueError):
        merge.pairs([a])


def test_training_and_merging_use_the_same_pinned_base():
    assert sft.BASE == merge.BASE
    assert sft.REVISION == merge.REVISION
    assert len(merge.REVISION) == 40  # a commit, not a branch name


dequantize = load("dequantize")


def test_packed_weights_are_grouped_and_the_rest_copied():
    keys = [
        "model.language_model.layers.0.mlp.up_proj.weight_packed",
        "model.language_model.layers.0.mlp.up_proj.weight_scale",
        "model.language_model.layers.0.mlp.up_proj.weight_shape",
        "model.language_model.layers.0.linear_attn.in_proj_a.weight",
        "model.language_model.layers.0.input_layernorm.weight",
    ]
    packed, copied = dequantize.plan(keys)
    assert packed == {
        "model.language_model.layers.0.mlp.up_proj.weight": {
            "packed": keys[0],
            "scale": keys[1],
            "shape": keys[2],
        }
    }
    assert copied == keys[3:]


def test_a_packed_weight_missing_its_scale_is_refused():
    with pytest.raises(ValueError, match="missing a part"):
        dequantize.plan(["a.weight_packed", "a.weight_shape"])


def test_the_dense_copy_must_match_the_bases_layout():
    base = {"a.weight": [4, 64], "b.weight": [4]}
    dequantize.check_layout({"a.weight": [4, 64], "b.weight": [4]}, base)
    with pytest.raises(ValueError, match="missing"):
        dequantize.check_layout({"a.weight": [4, 64]}, base)
    with pytest.raises(ValueError, match="shapes differ"):
        dequantize.check_layout({"a.weight": [4, 32], "b.weight": [4]}, base)


def test_the_dequantized_base_is_the_one_training_otherwise_uses():
    # Same base model and revision as sft.py, so the config and tokenizer
    # copied with the AWQ weights are the ones the adapter is trained with.
    assert (dequantize.BASE, dequantize.BASE_REVISION) == (sft.BASE, sft.REVISION)


def test_training_takes_a_local_base_without_a_revision(tmp_path):
    assert sft.base_args(None) == (sft.BASE, sft.REVISION)
    (tmp_path / "config.json").write_text("{}")
    assert sft.base_args(str(tmp_path)) == (str(tmp_path), None)
    with pytest.raises(SystemExit):
        sft.base_args(str(tmp_path / "nowhere"))


quantize = load("quantize")


def matches(pattern, name):
    return re.fullmatch(pattern.removeprefix("re:"), name) is not None


def test_requantizing_keeps_unquantized_what_production_left_unquantized():
    layer = "model.language_model.layers.4.linear_attn."
    skipped = [
        layer + "in_proj_a",
        layer + "in_proj_b",
        "lm_head",
        "model.language_model.embed_tokens",
        "model.visual.blocks.0.mlp.linear_fc1",
    ]
    quantized = [
        layer + "in_proj_qkv",
        layer + "in_proj_z",
        layer + "out_proj",
        "model.language_model.layers.3.self_attn.q_proj",
        "model.language_model.layers.0.mlp.up_proj",
    ]
    assert all(any(matches(p, n) for p in quantize.IGNORE) for n in skipped)
    assert not any(matches(p, n) for p in quantize.IGNORE for n in quantized)


def test_smoothing_touches_only_the_full_attention_layers():
    qkv = quantize.mappings()[0]
    assert matches(qkv["smooth_layer"], "model.language_model.layers.7.input_layernorm")
    assert not matches(
        qkv["smooth_layer"], "model.language_model.layers.6.input_layernorm"
    )
    assert not matches(
        qkv["smooth_layer"], "model.language_model.layers.27.input_layernorm.x"
    )


def test_the_scheme_is_production_s_four_bit_groups_of_32():
    w = quantize.scheme()["weights"]
    assert (w["num_bits"], w["group_size"], w["symmetric"], w["observer"]) == (
        4,
        32,
        True,
        "mse",
    )


def test_calibration_draws_the_same_training_examples_every_time():
    rows = [{"messages": [{"role": "user", "content": str(i)}]} for i in range(1000)]
    first = quantize.calibration(rows, n=10)
    assert first == quantize.calibration(rows, n=10)
    assert len(first) == 10 and first != [r["messages"] for r in rows[:10]]
