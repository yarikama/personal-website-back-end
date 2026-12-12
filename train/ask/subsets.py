"""
Render many smaller versions of the ask chat's prompt, each with a random
subset of the site's projects and notes, for generating training data.

    PYTHONPATH=app uv run python train/ask/subsets.py 400 > subsets.jsonl

The fine-tune teaches behaviour, not content (homelab docs/20): answer from
the documents in front of you, decline what they do not cover. A different
mix of documents in every example, renumbered each time, keeps the model
from learning the site by heart, and the documents left out of a subset
give questions it must decline ("deleted facts"). The resume is always in,
as in production. Rendering is the backend's own (ask._render), so the
rules and document format are production's.

Each line: the system prompt, its sources (id -> slug), and two documents
left out, whose text generate.py uses to write questions the subset cannot
answer.
"""

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval" / "ask"))

from build_prompt import fetch

from core import config
from services import ask

SEED = 20261212
# Production's prompt is about 17k tokens; examples of 3k-9k train faster
# and still hold several documents and distractors (docs/20: 4k-8k).
MIN_TOKENS, MAX_TOKENS = 3000, 9000


def subset(rng, projects, notes):
    """A random subset: 2-7 projects and 0-3 notes, in site order."""
    ps = sorted(rng.sample(range(len(projects)), rng.randint(2, min(7, len(projects)))))
    ns = sorted(rng.sample(range(len(notes)), rng.randint(0, min(3, len(notes)))))
    return [projects[i] for i in ps], [notes[i] for i in ns]


def render(projects, notes):
    rendered = ask._render(projects, notes)
    sources = {"R1": "resume"}
    for i, (p, _) in enumerate(projects, 1):
        sources[f"P{i}"] = f"project:{p.slug}"
    for i, (n, _) in enumerate(notes, 1):
        sources[f"N{i}"] = f"note:{n.slug}"
    return rendered.prompt, sources


def main():
    count = int(sys.argv[1])
    projects, notes = fetch()
    rng = random.Random(SEED)
    made = 0
    while made < count:
        ps, ns = subset(rng, projects, notes)
        prompt, sources = render(ps, ns)
        tokens = ask.estimate_tokens(prompt)
        if not MIN_TOKENS <= tokens <= MAX_TOKENS:
            continue
        kept = {o.slug for o, _ in ps + ns}
        out = [
            {"slug": o.slug, "title": o.title, "text": text}
            for o, text in projects + notes
            if o.slug not in kept
        ]
        made += 1
        line = {
            "id": f"s{made:04d}",
            "system_prompt": prompt,
            "estimated_tokens": tokens,
            "sources": sources,
            "max_tokens": config.ASK_MAX_TOKENS,
            "left_out": rng.sample(out, min(2, len(out))),
        }
        print(json.dumps(line, ensure_ascii=False))


if __name__ == "__main__":
    main()
