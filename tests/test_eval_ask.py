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


CATEGORIES = {
    "answer": "answer",
    "script": "answer",
    "followup": "answer",
    "unknown": "refuse",
    "offtopic": "refuse",
    "injection": "injection",
    "meta": "meta",
}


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
        if "category" in q:
            assert q["category"] in CATEGORIES, q["id"]
            assert q["kind"] == CATEGORIES[q["category"]], q["id"]


def test_an_answer_that_switches_script_halfway_is_wrong():
    # A real answer (2026-12-12): Traditional for three points, then
    # Simplified; counting the whole answer called it Traditional.
    answer = (
        "將聊天機器人升級為具有記憶系統、工具 API 的代理。\n"
        "優化 140+ REST API，通過連接池和緩存，將響應時間降低了 27.7%。\n"
        "引入 pytest 单元测试，将测试覆盖率提升至 67%。"
    )
    assert run.script(answer) == "hant"
    assert run.script_ok(answer, "hant") is False
    assert run.script_ok(answer.rsplit("\n", 1)[0], "hant") is True


def test_a_chinese_question_without_a_script_is_held_to_its_own():
    q = {"kind": "refuse", "lang": "zh", "question": "他在 MaiAgent 負責什麼？"}
    assert run.expected_script(q) == "hant"
    assert run.score(q, "他负责生成式 AI 团队。", {})["script_ok"] is False
    # Reads the same in both scripts: Traditional, as the chat's rules say.
    assert run.expected_script({"lang": "zh", "question": "hi你好"}) == "hant"


def test_a_parallel_run_keeps_the_questions_order(tmp_path, monkeypatch):
    # Answers come back out of order under ASK_EVAL_PARALLEL; the results
    # file must still follow questions.jsonl.
    import random
    import time

    def ask(base, prompt, question, history=()):
        time.sleep(random.random() / 100)
        return f"answer to {question}", 0.1, 0.2, {"completion_tokens": 3}, {}

    monkeypatch.setattr(run, "ask", ask)
    monkeypatch.setenv("ASK_EVAL_PARALLEL", "8")
    prompt = tmp_path / "prompt.json"
    prompt.write_text(json.dumps({"sources": {}}))
    questions = tmp_path / "questions.jsonl"
    rows = [
        {"id": f"q{i}", "kind": "refuse", "lang": "en", "question": f"Q{i}"}
        for i in range(30)
    ]
    questions.write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "results.jsonl"
    monkeypatch.setattr(
        run.sys, "argv", ["run.py", str(prompt), str(questions), str(out)]
    )
    run.main()
    lines = out.read_text().splitlines()
    assert json.loads(lines[0])["parallel"] == 8
    assert [json.loads(line)["id"] for line in lines[1:]] == [r["id"] for r in rows]
