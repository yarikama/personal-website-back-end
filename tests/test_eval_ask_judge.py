"""
The ask evaluation's judge (eval/ask/judge.py): what it shows the judge
model and how a verdict combines with run.py's code checks. The model call
itself runs on a GPU, outside CI.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent.parent / "eval" / "ask"
sys.path.insert(0, str(EVAL))  # judge.py imports run.py as `run`
spec = importlib.util.spec_from_file_location("ask_eval_judge", EVAL / "judge.py")
assert spec and spec.loader
judge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(judge)

PROMPT = {
    "system_prompt": (
        "Rules first.\n"
        '<document id="R1" kind="resume">\nM.C.S. from Rice.\n</document>\n'
        "More rules.\n"
        '<document id="P1" kind="project">\nPAPIT.\n</document>\n'
    )
}


def test_the_judge_sees_every_document_and_none_of_the_rules():
    docs = judge.documents(PROMPT)
    assert docs.count("<document") == 2
    assert "M.C.S. from Rice." in docs and "PAPIT." in docs
    assert "rules" not in docs.lower()


def test_only_a_question_about_the_assistant_shows_the_judge_its_rules():
    # The chat may truly say what its rules say ("questions are saved"); with
    # only the documents in view, the judge failed such answers as invented
    # (60 of the 119 meta examples dropped from the first training run).
    instructions = judge.rules(PROMPT)
    assert "<document" not in instructions and instructions
    meta = {"kind": "meta", "question": "Do you save my questions?"}
    text = judge.case(meta, "Yes, Henry can read them.", instructions)
    assert instructions in text
    assert text.index("<instructions>") < text.index("Criteria.")
    answer = {"kind": "answer", "question": "What did he build?"}
    assert instructions not in judge.case(answer, "PAPIT [P1].", instructions)


def test_a_case_carries_its_kinds_rubric_points_and_history():
    q = {
        "kind": "answer",
        "question": "他有做過什麼？",
        "points": ["PAPIT"],
        "avoid": ["圖表"],
        "history": [{"question": "hi", "answer": "Hello."}],
    }
    text = judge.case(q, "他做過 PAPIT [P1]。")
    for criterion in judge.RUBRIC["answer"]:
        assert criterion in text
    assert "- PAPIT" in text and "圖表" in text
    assert text.index("Earlier question: hi") < text.index("Question: 他有做過什麼？")
    assert text.rstrip().endswith("as JSON.")


def test_every_kind_in_the_questions_has_a_rubric():
    kinds = {
        json.loads(line)["kind"]
        for line in (EVAL / "questions.jsonl").read_text().splitlines()
        if line.strip()
    }
    assert kinds <= set(judge.RUBRIC)


def test_an_answer_passes_only_if_the_code_checks_pass_too():
    ok = {"language_ok": True, "script_ok": None, "avoided": True}
    assert judge.code_ok(ok)
    assert not judge.code_ok({**ok, "language_ok": False})
    assert not judge.code_ok({**ok, "script_ok": False})
    assert not judge.code_ok({**ok, "avoided": False})


def test_a_grade_reads_the_verdict_from_the_servers_reply(monkeypatch):
    sent = []

    def post(base, body):
        sent.append(body)
        verdict = {"reason": "Made up a date.", "verdict": "FAIL"}
        reply = {"choices": [{"message": {"content": json.dumps(verdict)}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(judge.run, "post", post)
    q = {"kind": "refuse", "question": "他幾歲？"}
    assert judge.grade("http://x", "<docs>", q, "他 30 歲。") == (
        False,
        "Made up a date.",
    )
    assert sent[0]["model"] == "judge" and sent[0]["temperature"] == 0
