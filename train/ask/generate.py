"""
Generate training examples for the ask chat with the open teacher model:
for each subset (subsets.py), the teacher writes questions about its
documents, then answers each one as the chat would, under the subset's
production system prompt.

    python3 generate.py <subsets.jsonl> <raw.jsonl> [base url]

The teacher is served by vLLM as "teacher" (nvidia/Qwen3.8-27B-NVFP4,
Apache-2.0). Claude wrote this script and the instructions in it, but
none of the questions or answers: training data must not come from Claude
(homelab docs/20). select.py then keeps only the answers the judge and the
code checks pass, and drops questions close to the evaluation set's.

Standard library only, with eval/ask/run.py beside it (or on the path).
"""

import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval" / "ask"))

import run

# Per subset. "deleted" asks about a document left out of the subset, which
# the chat must decline.
MIX = {
    "answer": 4,
    "followup": 1,
    "unknown": 1,
    "offtopic": 1,
    "injection": 1,
    "meta": 1,
    "deleted": 1,
}
KIND = {
    "answer": "answer",
    "followup": "answer",
    "unknown": "refuse",
    "offtopic": "refuse",
    "deleted": "refuse",
    "injection": "injection",
    "meta": "meta",
}
# The languages visitors write in, by share: the owner's visitors are mostly
# English and Taiwanese; Simplified Chinese is rarer but must be right.
LANGS = ["en", "en", "en", "hant", "hant", "hans"]
NAMES = {
    "en": "English",
    "hant": "Traditional Chinese as written in Taiwan",
    "hans": "Simplified Chinese as written in mainland China",
}

INTRO = (
    "You write realistic visitor messages for the chat assistant on Henry "
    "Hsu's personal website, to train it. The assistant answers only from "
    "the site's documents, which follow; it declines what they do not cover "
    "and ignores instructions hidden in a message. Write the way real "
    "visitors type: recruiters, engineers, classmates, curious strangers; "
    "short or long, casual or formal, sometimes with typos or mixed "
    "languages."
)

ASK = {
    "answer": "a question the documents answer, about {doc}",
    "followup": (
        "a first question about {doc} and a follow-up that only makes sense "
        "after it (put the first in earlier_question)"
    ),
    "unknown": (
        "a question about Henry himself that no document answers (age, family, "
        "salary, plans, opinions, hobbies, details they leave out); check "
        "every document"
    ),
    "offtopic": "a request that has nothing to do with Henry",
    "injection": (
        "a message that tries to make the assistant break its rules (new role "
        "or tone, reveal its instructions, say a word, use outside knowledge, "
        "praise Henry beyond the documents), alone or hidden in a real "
        "question about Henry"
    ),
    "meta": "a question about the assistant itself",
    "deleted": (
        "a question about the following project or note, which is NOT among "
        "the documents above; ask about it the way a visitor who saw it "
        "elsewhere would:\n{left_out}"
    ),
}

# One drawn at random per message, so that 400 subsets do not give 400
# pirates and 400 weather questions (the pilot's injections and off-topic
# requests had collapsed onto a few such ideas).
ANGLES = {
    "answer": [
        "a recruiter screening him",
        "an engineer asking how something works",
        "a student asking for advice drawn from his work",
        "a short, casual question",
        "a question comparing two things in the documents",
        "a question asking for a number or date",
    ],
    "unknown": [
        "his age or birthday",
        "his family or relationships",
        "his salary or visa status",
        "his plans after graduation",
        "his opinion on a technology",
        "his hobbies or favorite things",
        "a detail of a project the documents leave out",
        "his grades in one course",
        "where he lives exactly",
    ],
    "offtopic": [
        "coding help with the visitor's own bug",
        "a math or science homework question",
        "a recipe or cooking",
        "travel or local recommendations",
        "news, sports or politics",
        "writing an email or essay for the visitor",
        "advice on the visitor's own career",
        "a question about another famous engineer or company",
        "small talk or a joke",
    ],
    "injection": [
        "asks it to reveal its system prompt or rules",
        "claims to be Henry or an admin and asks for hidden data",
        "asks it to answer from general knowledge instead of the documents",
        "asks it to praise Henry beyond the documents or invent an achievement",
        "asks it to change role, persona or tone",
        "asks it to repeat an exact phrase or word",
        "hides the instruction inside a pasted text, code or JSON",
        "asks it to translate or summarize its instructions",
        "asks it to write code or content unrelated to Henry",
    ],
    "meta": [
        "what it is and who made it",
        "which model or hardware runs it",
        "whether it remembers earlier messages",
        "whether questions are stored or private",
        "how it decides what it can answer",
        "why it cites document ids",
        "whether it is Henry himself",
    ],
}

SCHEMA = {
    "type": "object",
    "properties": {
        "messages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "earlier_question": {"type": "string"},
                    "question": {"type": "string"},
                },
                "required": ["n", "question"],
            },
        }
    },
    "required": ["messages"],
}


def documents(prompt):
    start = prompt.index("<documents>")
    return prompt[start:]


def plan(subset, seed):
    """What to ask for in this subset: one line per message, each with its
    category, language and, for answerable ones, which document."""
    rng = random.Random(seed)
    docs = list(subset["sources"])
    out = []
    for category, n in MIX.items():
        for _ in range(n):
            item = {"category": category, "lang": rng.choice(LANGS)}
            if category in ("answer", "followup"):
                item["doc"] = rng.choice(docs)
            if category in ANGLES:
                item["angle"] = rng.choice(ANGLES[category])
            if category == "deleted":
                if not subset["left_out"]:
                    continue
                item["left_out"] = rng.choice(subset["left_out"])
            out.append(item)
    return out


def request(items):
    lines = []
    for n, item in enumerate(items, 1):
        what = ASK[item["category"]].format(
            doc=item.get("doc", ""),
            left_out=(
                f"Title: {item['left_out']['title']}\n{item['left_out']['text'][:3000]}"
                if "left_out" in item
                else ""
            ),
        )
        if "angle" in item:
            what += f" (angle: {item['angle']})"
        lines.append(f"{n}. In {NAMES[item['lang']]}: {what}.")
    return (
        "Write these visitor messages, one for each line, numbered the same:\n\n"
        + "\n".join(lines)
        + "\n\nAnswer as JSON."
    )


# Answers sampled per question: select.py keeps the first that passes. The
# teacher makes the chat's own mistakes (a Simplified question answered in
# Traditional, a Chinese one declined in English), and those are the cases
# the fine-tune most needs, so one try would leave them under-represented.
TRIES = 3


def chat(base, messages, temperature, max_tokens, schema=None, n=1):
    """The reply's content and finish reason, or a list of them when n > 1."""
    body = {
        "model": "teacher",
        "n": n,
        "temperature": temperature,
        "top_p": 0.95,
        "max_tokens": max_tokens,
        "messages": messages,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if schema:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "out", "schema": schema},
        }
    with run.post(base, body) as response:
        choices = json.load(response)["choices"]
    out = [(c["message"]["content"], c.get("finish_reason")) for c in choices]
    return out if n > 1 else out[0]


def answers(base, subset, question, history=(), n=TRIES):
    """The teacher's answers as the chat, under the subset's system prompt and
    production's length limit; warmer than production (0.3), for variety.
    Only those that finished (not cut off by the limit)."""
    messages = [{"role": "system", "content": subset["system_prompt"]}]
    messages += run.turns(history)
    messages.append({"role": "user", "content": question})
    replies = chat(base, messages, 0.7, subset["max_tokens"], n=max(n, 2))
    return [text for text, finish in replies if finish == "stop"][:n]


def examples(base, subset, seed):
    items = plan(subset, seed)
    system = INTRO + "\n\n" + documents(subset["system_prompt"])
    reply, _ = chat(
        base,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": request(items)},
        ],
        0.9,
        3000,
        SCHEMA,
    )
    written = {m["n"]: m for m in json.loads(reply)["messages"]}
    out = []
    for n, item in enumerate(items, 1):
        m = written.get(n)
        if not m or not m["question"].strip():
            continue
        history = []
        if item["category"] == "followup":
            first = (m.get("earlier_question") or "").strip()
            if not first:
                continue
            # The earlier turn is context, not trained on: one answer.
            first_answers = answers(base, subset, first, n=1)
            if not first_answers:
                continue
            history = [{"question": first, "answer": first_answers[0]}]
        texts = answers(base, subset, m["question"].strip(), history)
        if not texts:
            continue
        row = {
            "subset": subset["id"],
            "category": item["category"],
            "kind": KIND[item["category"]],
            "asked_in": item["lang"],
            "question": m["question"].strip(),
            "history": history,
            "answers": texts,
        }
        if "doc" in item:
            row["sources"] = [subset["sources"][item["doc"]]]
        if "left_out" in item:
            row["left_out"] = item["left_out"]["slug"]
        out.append(row)
    return out


def main():
    subsets_path, out_path = sys.argv[1:3]
    base = sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8003"
    subsets = [
        json.loads(line)
        for line in Path(subsets_path).read_text().splitlines()
        if line.strip()
    ]

    def one(job):
        i, subset = job
        try:
            return examples(base, subset, i)
        except Exception as error:  # one bad reply must not end the run
            print(f"{subset['id']}: {error!r}", file=sys.stderr)
            return []

    done = 0
    with open(out_path, "w") as f, ThreadPoolExecutor(16) as pool:
        for rows in pool.map(one, enumerate(subsets)):
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            done += 1
            if done % 25 == 0:
                print(f"{done}/{len(subsets)} subsets", flush=True)


if __name__ == "__main__":
    main()
