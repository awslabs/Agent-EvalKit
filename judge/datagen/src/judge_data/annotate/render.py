"""Fill evidence into rubric prompts, whose evidence slots are written `{context}` style."""
from __future__ import annotations

import json
import re
from pathlib import Path

# The evidence slots a rubric prompt can carry.
SLOTS = ("context", "assistant_turn", "available_tools", "tool_turn")

# For detecting unfilled {slot} placeholders
PLACEHOLDER_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
# A `<<MARKER>>` style placeholder is not a slot this filler knows.
MARKER_RE = re.compile(r"<<([A-Z_]+)>>")


def load_rubric(path: str | Path, rubric_id: str) -> dict:
    with Path(path).open() as f:
        for line in f:
            r = json.loads(line)
            if r.get("rubric_id") == rubric_id:
                return r
    raise KeyError(f"{rubric_id} not in {path}")


def fill(rubric: dict, evidence: dict[str, str]) -> str:
    """Substitute evidence into the rubric's rendered prompt. Evidence keys are the slot names:
    context, assistant_turn, available_tools, tool_turn. One pass over the template, so evidence that
    itself contains a placeholder is not filled again."""
    p = rubric["rendered_prompt"]
    slots = re.compile("|".join(re.escape("{" + s + "}") for s in SLOTS if s in evidence) or r"(?!)")
    return slots.sub(lambda m: evidence[m.group(0)[1:-1]], p)


def unfillable(record: dict) -> set[str]:
    """Placeholders in the template that nothing here knows how to fill."""
    p = record["rendered_prompt"]
    return (set(PLACEHOLDER_RE.findall(p)) - set(SLOTS)) | {f"<<{m}>>" for m in MARKER_RE.findall(p)}
