"""
The ask evaluation's candidate checker (eval/ask/vet.py): what the judge
model is asked about each of the teacher's candidate questions. The model
call itself runs on a GPU.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent.parent / "eval" / "ask"
sys.path.insert(0, str(EVAL))  # vet.py imports run.py and judge.py
spec = importlib.util.spec_from_file_location("ask_eval_vet", EVAL / "vet.py")
assert spec and spec.loader
vet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vet)
propose_spec = importlib.util.spec_from_file_location(
    "ask_eval_propose_for_vet", EVAL / "propose.py"
)
assert propose_spec and propose_spec.loader
propose = importlib.util.module_from_spec(propose_spec)
propose_spec.loader.exec_module(propose)


def test_every_proposed_category_has_checks():
    assert set(vet.CHECK) == set(propose.ASK)


def test_a_case_shows_the_checks_history_question_and_points():
    c = {
        "category": "followup",
        "question": "What language?",
        "points": ["C++"],
        "history": [{"question": "What is P7?", "answer": "A database engine."}],
    }
    text = vet.case(c)
    for line in vet.CHECK["followup"]:
        assert line in text
    assert text.index("Earlier answer: A database engine.") < text.index(
        "Question: What language?"
    )
    assert "- C++" in text


def test_a_check_reads_the_judges_reply(monkeypatch):
    def post(base, body):
        assert body["model"] == "judge" and body["temperature"] == 0
        content = json.dumps({"problem": " P3 never says React. ", "ok": False})
        reply = {"choices": [{"message": {"content": content}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(vet.run, "post", post)
    c = {"category": "answer", "question": "Q?", "points": ["React"]}
    assert vet.check("http://x", "system", c) == {
        "ok": False,
        "problem": "P3 never says React.",
    }
