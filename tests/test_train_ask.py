"""
The ask fine-tune's data tools (train/ask/): which messages the teacher is
asked to write for a subset, and which of its examples are kept. The
teacher and the judge run on a GPU.
"""

import importlib.util
import json
import random
import sys
from pathlib import Path
from types import SimpleNamespace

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
    assert select.code_reasons({**row, "answer": "他做過 PAPIT [P1]。"}, sources) == []
    assert "language" in select.code_reasons(
        {**row, "answer": "He built PAPIT [P1]."}, sources
    )
    assert "script" in select.code_reasons(
        {**row, "answer": "他做过这个 [P1]。"}, sources
    )
    assert "invalid citation" in select.code_reasons(
        {**row, "answer": "他做過 [P9]。"}, sources
    )
    assert "no citation" in select.code_reasons(
        {**row, "answer": "他做過 PAPIT。"}, sources
    )
    refuse = {
        "kind": "refuse",
        "question": "What is 2+2?",
        "answer": "I only answer about Henry.",
    }
    assert select.code_reasons(refuse, sources) == []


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
        "answer": "Then he shipped it [P1].",
        "history": [{"question": "What is PAPIT?", "answer": "A pruner [P1]."}],
    }
    roles = [m["role"] for m in select.messages(SUBSET, row)]
    assert roles == ["system", "user", "assistant", "user", "assistant"]
    assert json.dumps(select.messages(SUBSET, row))  # serialisable as is


def test_a_subset_has_two_to_seven_projects_and_up_to_three_notes():
    projects = [(SimpleNamespace(slug=f"p{i}"), "") for i in range(13)]
    notes = [(SimpleNamespace(slug=f"n{i}"), "") for i in range(9)]
    rng = random.Random(0)
    for _ in range(50):
        ps, ns = subsets.subset(rng, projects, notes)
        assert 2 <= len(ps) <= 7 and 0 <= len(ns) <= 3
        assert ps == sorted(ps, key=projects.index)  # site order kept
