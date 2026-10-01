"""Prompts (Appendix C.2). The texts live in `pipeline/prompts/<name>_<version>.md`; every `llm_calls` row
records `PROMPT_VERSION`. Changing a prompt means a new file and version, and an eval run (§16).

Template instructions and field descriptions are client-supplied, untrusted text (§11): they go into
delimited sections after the system rules, and anything that looks like our delimiters is defused so
the text can't close its section early.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass
from pathlib import Path

from docextract.templates.service import ResolvedTemplate
from docextract.templates.validation import ValidationReport

PROMPT_VERSION = 1
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
MAX_CANDIDATE_DESCRIPTION = 300

EXTRACTION_PROMPT = (
    "Extract the data from the document below into one JSON object that matches the schema. "
    "The document's pages follow."
)
CLASSIFICATION_PROMPT = "Classify the document below. Its first page follows."

_DELIMITER = re.compile(r"</?\s*(template_instructions|templates|page_text)\b[^>]*>", re.IGNORECASE)


def defuse(text: str) -> str:
    """Neutralize our section delimiters inside untrusted text."""
    return _DELIMITER.sub(lambda match: match.group(0).replace("<", "\u2039").replace(">", "\u203a"), text)


@functools.cache
def _load(name: str) -> str:
    return (PROMPTS_DIR / f"{name}_{PROMPT_VERSION:03d}.md").read_text(encoding="utf-8")


def extraction_system(instructions: str | None) -> str:
    return _load("system").replace("{instructions}", defuse((instructions or "").strip()) or "(none)")


@dataclass(frozen=True)
class Candidate:
    """A template the classifier may choose."""

    key: str
    name: str
    document_type: str
    description: str | None = None


def classification_candidate(template: ResolvedTemplate) -> Candidate:
    """A template as the classifier sees it: its `description` says which documents it covers; templates
    without one fall back to their extraction instructions (D-035)."""
    definition = template.parsed()
    return Candidate(
        template.key, template.name, template.document_type, definition.description or definition.instructions
    )


def classification_system(candidates: list[Candidate]) -> str:
    lines = []
    for candidate in candidates:
        line = f"- key: {candidate.key} | name: {candidate.name} | document type: {candidate.document_type}"
        if candidate.description:
            line += f" | description: {candidate.description[:MAX_CANDIDATE_DESCRIPTION]}"
        lines.append(defuse(line))
    return _load("classify").replace("{templates}", "\n".join(lines))


def escalation_feedback(report: ValidationReport) -> str:
    """C.1 step 10: the specific failures, and a reminder not to force numbers to agree."""
    failures = [check for check in report.errors if check.detail]
    listed = "\n".join(
        f"- {check.rule}{f' ({check.field})' if check.field else ''}: {check.detail}" for check in failures
    )
    return (
        "A previous extraction of this document failed these consistency checks:\n"
        f"{listed}\n\n"
        "Re-read the parts of the document these checks refer to (for example the line items and the totals "
        "block) and extract the whole document again. Copy every value exactly as printed: if the document "
        "itself is inconsistent, keep the printed values rather than adjusting them to pass the checks."
    )
