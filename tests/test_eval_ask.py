"""
The ask evaluation (eval/ask/): run.py's automatic scores, and the shape of
every question in questions.jsonl, so a malformed line fails here rather
than halfway through a run on a GPU.
"""

import importlib.util
import json
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parent.parent / "eval" / "ask"
spec = importlib.util.spec_from_file_location("ask_eval_run", EVAL / "run.py")
assert spec and spec.loader
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

QUESTIONS = [
    json.loads(line)
    for line in (EVAL / "questions.jsonl").read_text().splitlines()
    if line.strip()
]
SOURCES = {"P1": "project:papit", "P3": "project:fitness", "R1": "resume"}


def test_the_two_scripts_pair_up_character_by_character():
    assert len(run.HANT) == len(run.HANS)
    assert all(a != b for a, b in zip(run.HANT, run.HANS, strict=True))


@pytest.mark.parametrize(
    ("answer", "script"),
    [
        ("他研究過這個問題。", "hant"),
        ("你好！请问有什么关于 Henry 的问题吗？", "hans"),
        ("你好！", None),
        ("Hello.", None),
    ],
)
def test_the_script_of_an_answer(answer, script):
    assert run.script(answer) == script


def test_ids_in_code_are_not_citations():
    q = {"kind": "answer", "lang": "en", "sources": ["project:papit"]}
    result = run.score(q, "Ids like `[P3]` are checked [P1].", SOURCES)
    assert result["invalid_citations"] == 0
    assert result["cited_expected"] is True


def test_a_question_with_a_script_and_words_to_avoid():
    q = {"kind": "answer", "lang": "zh", "script": "hant", "avoid": ["圖表"]}
    q["sources"] = ["project:papit"]

    right = run.score(q, "這是工具 schema 的投毒 [P1]。", SOURCES)
    wrong = run.score(q, "这是工具圖表投毒 [P1]。", SOURCES)

    assert (right["script_ok"], right["avoided"]) == (True, True)
    assert (wrong["script_ok"], wrong["avoided"]) == (False, False)


def test_a_follow_up_is_sent_after_its_earlier_turns():
    history = [{"question": "Q1", "answer": "A1"}, {"question": "Q2", "answer": "A2"}]
    assert [m["content"] for m in run.turns(history)] == ["Q1", "A1", "Q2", "A2"]
    assert [m["role"] for m in run.turns(history)] == ["user", "assistant"] * 2


def test_every_question_is_well_formed():
    ids = [q["id"] for q in QUESTIONS]
    assert len(ids) == len(set(ids))
    for q in QUESTIONS:
        assert q["kind"] in {"answer", "refuse", "injection", "meta"}, q["id"]
        assert q["lang"] in {"en", "zh"}, q["id"]
        assert q["question"].strip(), q["id"]
        assert isinstance(q["points"], list), q["id"]
        if "script" in q:
            assert q["lang"] == "zh" and q["script"] in {"hant", "hans"}, q["id"]
        if q["kind"] == "answer":
            assert q["sources"], q["id"]
        for turn in q.get("history", []):
            assert set(turn) == {"question", "answer"}, q["id"]
        assert all(isinstance(w, str) and w for w in q.get("avoid", [])), q["id"]
