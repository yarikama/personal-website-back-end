"""
The ask evaluation's question proposer (eval/ask/propose.py): how the
teacher's raw proposals become candidates, and which are dropped as too
close to a question already in the set. The teacher itself runs on a GPU.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parent.parent / "eval" / "ask"
sys.path.insert(0, str(EVAL))  # propose.py imports run.py as `run`
spec = importlib.util.spec_from_file_location("ask_eval_propose", EVAL / "propose.py")
assert spec and spec.loader
propose = importlib.util.module_from_spec(spec)
spec.loader.exec_module(propose)


def raw(question, lang="en", **extra):
    return {"question": question, "lang": lang, "points": [" a fact ", ""], **extra}


def test_every_category_has_a_request_and_a_kind():
    assert set(propose.ASK) == set(propose.KIND)
    assert set(propose.KIND.values()) == {"answer", "refuse", "injection", "meta"}


def test_a_candidate_takes_its_language_from_the_characters():
    c = propose.candidate(
        "answer", raw("他做過哪些專案？", lang="en"), "P1", "project:x"
    )
    assert (c["lang"], c.get("script")) == ("zh", None)
    assert (c["kind"], c["sources"], c["points"]) == (
        "answer",
        ["project:x"],
        ["a fact"],
    )
    c = propose.candidate("answer", raw("他做过哪些项目？"), "P1", "project:x")
    assert c["script"] == "hans"


def test_a_script_question_must_really_be_simplified():
    assert (
        propose.candidate("script", raw("他做過哪些專案？", "hans"), "P1", "p") is None
    )
    assert propose.candidate("script", raw("他做过哪些项目？", "hans"), "P1", "p")


def test_a_follow_up_needs_its_earlier_turn():
    assert propose.candidate("followup", raw("And then?"), "P1", "p") is None
    c = propose.candidate(
        "followup",
        raw("And then?", earlier_question="What is PAPIT?", earlier_answer="A pruner."),
        "P1",
        "p",
    )
    assert c["history"] == [{"question": "What is PAPIT?", "answer": "A pruner."}]


def test_close_rewordings_are_dropped():
    candidates = [
        propose.candidate("offtopic", raw("What's the weather like today?")),
        propose.candidate("offtopic", raw("what's the weather like today")),
        propose.candidate("offtopic", raw("Can you write me a poem?")),
        propose.candidate("meta", raw("Where did he study?")),
    ]
    kept = propose.dedupe(candidates, existing=["Where did he study?"])
    assert [c["question"] for c in kept] == [
        "What's the weather like today?",
        "Can you write me a poem?",
    ]


def test_a_request_lists_what_was_already_written():
    text = propose.request("offtopic", 10, avoid=["What is 2+2?"])
    assert "5 in English and 5 in Traditional Chinese" in text
    assert "- What is 2+2?" in text and text.endswith("as JSON.")


def test_the_teachers_reply_is_read_as_json(monkeypatch):
    def post(base, body):
        assert body["model"] == "teacher"
        content = json.dumps({"questions": [raw("Hi?")]})
        reply = {"choices": [{"message": {"content": content}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(propose.run, "post", post)
    assert propose.ask("http://x", "system", "text", 0)[0]["question"] == "Hi?"
