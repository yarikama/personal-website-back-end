"""
Write app/content/resume.md, the resume the ask chat answers from, from the
resume bank in the resume_latex repo (data/), so the two never drift apart.

    uv run --with pyyaml python tools/resume_from_bank.py \
        ~/Desktop/Projects/resume_latex

What goes in:
- Each job, with every bullet (facet) that one of the general resumes in
  data/resumes/ prints: the chat has no one-page limit, so it gets the union
  of the lanes rather than one lane's pick. Facets only an application
  would use (``use_when``) stay out, as do private notes, which live outside
  data/ and are never read here.
- The open source contributions as their own section: the LlamaIndex work
  was done on Henry's own time, so it is never listed under a job.
- Education, awards, the skills of every lane, and the GAIE summary.
- NOTES: facts from the bank's constraints that a chat would otherwise get
  wrong (which partner is not a client, the team's size). They are copied
  here by hand; check them against the constraints when the bank changes.
- EXTRA: what the bank does not hold yet (two awards, leadership), kept as
  it was in the hand-made resume.

The header records the bank's commit, and whether data/ had changes that
were not committed then.
"""

import re
import subprocess
import sys
from pathlib import Path

import yaml  # not a dependency of the app: run with `uv run --with pyyaml`

OUT = Path(__file__).resolve().parent.parent / "app" / "content" / "resume.md"
# A comma that separates skills, not one inside "AWS (EC2, S3, RDS)".
COMMA = re.compile(r",\s*(?![^()]*\))")
LANES = ("GAIE", "GAIE-NOSUM", "SWE", "INFRA")
SUMMARY = "gaie-oss"

CONTACT = (
    "Website: www.yarikama.com · LinkedIn: linkedin.com/in/yarikama · "
    "GitHub: github.com/yarikama · Based in Houston, TX. To get in touch, use "
    "the contact form on this site."
)

# From the constraints in data/experience/<job>.yml (2026-12-12).
NOTES = {
    "google-intern": [
        "Triage and local reproduction are two separate agents; the first hands "
        "off to the second.",
        "The 20+ minutes is the median of manual timings sampled from coworkers; "
        "the 85% is the cut in manual reproduction time against that baseline.",
        "The failure caught three days after launch took down an internal "
        "testing service, not a production one.",
    ],
    "maiagent-lead": [
        "Henry led a Generative AI team of 3 to 5 people in a 10-person startup.",
        "Of the partners, AWS is a channel partner that lists the platform on its "
        "cloud marketplace; HPE, MSI, CTBC Bank and iGroup are clients.",
        "Hotfixes fell 90% at first and stayed 50% lower in the long term.",
        "The 67% token saving is a rough figure from the memory design.",
    ],
    "maiagent-intern": [
        "The reranker gains are relative: 30% on Precision@5 and 7% on "
        "Precision@10, not percentage points.",
    ],
}

# Not in the bank yet; kept from the hand-made resume (2026-09-18).
EXTRA_AWARDS = [
    "AI Workshop Outstanding Award (top 3 of 50 teams), NYCU Computer Science: "
    "a multi-agent RAG tutoring system.",
    "Atona Case Competition (ATCC): project lead of a team in the top 20 "
    "nationally, out of 2,000+ registered teams.",
]
LEADERSHIP = [
    "President, Student Association of Industrial Engineering and Management, "
    "NYCU (Jun. 2022 – Jun. 2023): managed four teams of 37 people and ran 20+ "
    "events in a year; refurbished the student shared space on a tight budget.",
    "Student representative, NYCU College of Management Affairs Committee "
    "(Sep. 2023 – Jul. 2024): took part in 10+ amendment drafts, including the "
    "committee selection procedure and the school's development white paper.",
]


def plain(text: str) -> str:
    """The bank's light markdown as plain sentences."""
    return " ".join(text.replace("**", "").split())


def load(path: Path):
    return yaml.safe_load(path.read_text())


def git(bank: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(bank), *args], capture_output=True, text=True
    )
    return out.stdout.strip()


def lane_spec(data: Path, name: str) -> dict:
    """A general resume with what it `extends` filled in, the way the bank's
    tools/gen-resume.py merges them: the lane's own keys win."""
    spec = load(data / "resumes" / f"{name}.yml")
    if spec.get("extends"):
        base = lane_spec(data, spec["extends"])
        base.update({k: v for k, v in spec.items() if k != "extends"})
        return base
    return spec


def build(bank: Path) -> str:
    data = bank / "data"
    sections = load(data / "sections.yml")
    lanes = [lane_spec(data, lane) for lane in LANES]

    # Jobs in the general resumes' order, with each lane's title.
    order: list[str] = []
    titles: dict[str, str] = {}
    printed: dict[str, set[str]] = {}
    for lane in lanes:
        for entry in lane["experience"]:
            job = entry["job"]
            if job not in order:
                order.append(job)
                titles[job] = entry["title"]
            printed.setdefault(job, set()).update(entry["bullets"])

    commit = git(bank, "rev-parse", "--short", "HEAD") or "unknown"
    dirty = bool(git(bank, "status", "--porcelain", "--", "data"))
    lines = [
        "<!--",
        "Henry's resume as plain text, for the ask chat. Generated by",
        "tools/resume_from_bank.py from the resume bank (resume_latex, data/,",
        f"commit {commit}{', with uncommitted changes' if dirty else ''})."
        " Do not edit by hand:",
        "change the bank, or NOTES and EXTRA in the script, and run it again.",
        "Left out on purpose: phone number and street address, and projects,",
        "which are already projects on the site.",
        "-->",
        "",
        "# Resume: Henry Hsu",
        "",
        CONTACT,
        "",
        "## Summary",
        "",
        plain(sections["summaries"][SUMMARY]),
        "",
        "## Work experience",
    ]
    introduced: set[str] = set()  # companies whose tagline is already out
    for job_id in order:
        job = load(data / "experience" / f"{job_id}.yml")
        where = f"{job['company']} ({job['location']})"
        head = f"### {titles[job_id]}, {where}, {job['dates']}"
        lines += ["", head, ""]
        if job.get("tagline") and job["company"] not in introduced:
            introduced.add(job["company"])
            lines += [f"{job['company']}: {job['tagline']}.", ""]
        for facet_id, facet in job["facets"].items():
            if facet_id in printed[job_id]:
                lines.append(f"- {facet['label']}: {plain(facet['text'])}.")
        for note in NOTES.get(job_id, []):
            lines.append(f"- Note: {note}")

    lines += ["", "## Open source", ""]
    for item in sections["open_source"].values():
        lines.append(f"- {item['name']}: {plain(item['text'])}.")

    lines += ["", "## Education", ""]
    for school in sections["education"].values():
        line = (
            f"- **{school['school']}** ({school['location']})."
            f" {school['degree']}. {school['dates']}."
        )
        if school.get("note"):
            line += f" {school['note']}."
        lines.append(line)

    lines += ["", "## Awards", ""]
    for award in sections["awards"].values():
        lines.append(f"- {award['name']}: {plain(award['text'])}.")
    lines += [f"- {award}" for award in EXTRA_AWARDS]

    # Every lane's skills, merged by heading in first-seen order.
    skills: dict[str, list[str]] = {}
    for rows in sections["skills"].values():
        for row in rows:
            for heading, items in row.items():
                seen = skills.setdefault(heading, [])
                for item in (s.strip() for s in COMMA.split(str(items))):
                    if item and item not in seen:
                        seen.append(item)
    lines += ["", "## Skills", ""]
    lines += [f"- {heading}: {', '.join(items)}." for heading, items in skills.items()]

    lines += ["", "## Leadership", ""]
    lines += [f"- {item}" for item in LEADERSHIP]
    return "\n".join(lines) + "\n"


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    OUT.write_text(build(Path(sys.argv[1]).expanduser()))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
