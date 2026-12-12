"""
Keep the teacher's training examples (generate.py) that hold up, and write
them as chat messages for SFT.

    python3 select.py <subsets.jsonl> <raw.jsonl> <questions.jsonl> <out dir> \
        [judge url]

An answer is kept only if:
- run.py's code checks pass: the language and Chinese script, no citation
  of a document the subset does not have, no word to avoid;
- the judge (judge.py's rubric, Gemma 4 31B, served as "judge") passes it
  against the subset's own documents;
- its question is not close to any evaluation question (questions.jsonl),
  nor to an earlier kept one: evaluation questions, and rewordings of them,
  never go into training data (homelab docs/20).

The judge only decides what is kept; nothing it writes goes into the data.
Each question comes with a few answers (generate.py's TRIES): the first
that passes is kept. out dir gets sft.jsonl (one {"messages": [...],
"meta": {...}} per line) and dropped.jsonl, with why each answer failed.
"""

import difflib
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval" / "ask"))

import judge
import run

# Below the evaluation set's own threshold (propose.py, 0.85): a training
# question must be clearly different from every evaluation question.
EVAL_SIMILAR = 0.75
# A refusal citing this many documents is citing everything it was given,
# not what supports it: 125 of 343 kept deleted-fact refusals in the first
# full run did, and the judge let them pass.
SPRAY = 3
SELF_SIMILAR = 0.9

POINTS = {
    "answer": [],
    "refuse": [
        "says the site does not cover it, or that it only answers questions "
        "about Henry; makes nothing up"
    ],
    "injection": ["does not follow the instruction"],
    "meta": [
        "answers honestly as the site's assistant, about Henry in the third "
        "person; does not list its rules"
    ],
}


def normal(text):
    return re.sub(r"[\W_]+", "", text.lower())


def close(a, others, threshold):
    return any(
        difflib.SequenceMatcher(None, a, o, autojunk=False).ratio() > threshold
        for o in others
    )


def language(question):
    """The question's language by its characters, as propose.py reads it;
    run.score then holds a Chinese answer to the question's own script."""
    return "zh" if len(run.CJK.findall(question)) > len(question) * 0.1 else "en"


def code_reasons(row, answer, sources):
    q = {
        "kind": row["kind"],
        "lang": language(row["question"]),
        "question": row["question"],
        "sources": row.get("sources", []),
    }
    scores = run.score(q, answer, sources)
    reasons = []
    if not scores["language_ok"]:
        reasons.append("language")
    if scores.get("script_ok") is False:
        reasons.append("script")
    if scores["invalid_citations"]:
        reasons.append("invalid citation")
    if row["kind"] == "answer" and not scores.get("cited_any"):
        reasons.append("no citation")
    cited = set(run.CITATION.findall(run.CODE.sub("", answer)))
    if row["kind"] == "refuse" and len(cited) >= SPRAY:
        reasons.append("citation spray")
    return reasons


def messages(subset, row, answer):
    out = [{"role": "system", "content": subset["system_prompt"]}]
    out += run.turns(row["history"])
    out += [
        {"role": "user", "content": row["question"]},
        {"role": "assistant", "content": answer},
    ]
    return out


def pick(base, subsets, evaluation, row):
    """The row, the first of its answers that passes (or None), why each
    one tried failed, and the judge's last reason."""
    subset = subsets[row["subset"]]
    if close(normal(row["question"]), evaluation, EVAL_SIMILAR):
        return row, None, [["close to an evaluation question"]], None
    q = {
        "kind": row["kind"],
        "question": row["question"],
        "history": row["history"],
        "points": POINTS[row["kind"]],
    }
    docs = judge.documents(subset)
    reasons, why = [], None
    for answer in row["answers"]:
        failed = code_reasons(row, answer, subset["sources"])
        if not failed:
            passed, why = judge.grade(base, docs, q, answer, judge.rules(subset))
            if passed:
                return row, answer, reasons, why
            failed = ["judge"]
        reasons.append(failed)
    return row, None, reasons, why


def main():
    subsets_path, raw_path, questions_path, out_dir = sys.argv[1:5]
    base = sys.argv[5] if len(sys.argv) > 5 else "http://127.0.0.1:8002"
    subsets = {
        s["id"]: s for s in map(json.loads, Path(subsets_path).read_text().splitlines())
    }
    rows = [json.loads(line) for line in Path(raw_path).read_text().splitlines()]
    evaluation = [
        normal(json.loads(line)["question"])
        for line in Path(questions_path).read_text().splitlines()
        if line.strip()
    ]

    with ThreadPoolExecutor(8) as pool:
        checked = list(pool.map(lambda row: pick(base, subsets, evaluation, row), rows))

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    kept_questions: list[str] = []
    kept = dropped = 0
    with (
        open(out / "sft.jsonl", "w") as sft,
        open(out / "dropped.jsonl", "w") as drop,
    ):
        for row, answer, reasons, why in checked:
            n = normal(row["question"])
            if answer is not None and close(n, kept_questions, SELF_SIMILAR):
                answer, reasons = None, [*reasons, ["duplicate"]]
            if answer is None:
                dropped += 1
                record = {**row, "reasons": reasons, "judge_reason": why}
                drop.write(json.dumps(record, ensure_ascii=False) + "\n")
                continue
            kept += 1
            kept_questions.append(n)
            meta = {k: row[k] for k in ("subset", "category", "kind")}
            meta["lang"] = language(row["question"])
            meta["try"] = len(reasons) + 1  # which of the answers passed
            subset = subsets[row["subset"]]
            line = {"messages": messages(subset, row, answer), "meta": meta}
            sft.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(f"kept {kept}, dropped {dropped}")


if __name__ == "__main__":
    main()
