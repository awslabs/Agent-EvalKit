"""Render a generated rubric into the prompt a judge receives. Pure logic, no LLM.

`generate.batch_generate` returns a rubric as prose (`task`) plus a `scale`. The judge sees the task
with `{context}` style evidence slots under headings, the scale as one `label: definition` line, and
an indented JSON schema output block.

The evidence slots depend on the evaluation level (SESSION sees the tool catalogue, TOOL_CALL also
sees the judged call), and come from one table so a filler can find every slot.

`render_record` emits the rubric library record schema. Output contract variants come from
`variants.py` and `annotate.contracts`.
"""
from __future__ import annotations

import json
import random
import re

# Evidence sections per level, in render order: (section heading, slot name).
EVIDENCE = {
    "SESSION": [("Context", "context"), ("Available Tools", "available_tools")],
    "TRACE": [("Context", "context"), ("Assistant Turn", "assistant_turn")],
    "TOOL_CALL": [("Context", "context"), ("Available Tools", "available_tools"),
                  ("Target Tool Call", "tool_turn")],
}

# Headings that frame {context} in the compact layout.
CONTEXT_HEADINGS = [
    "## Conversation record", "## Conversation History", "## Previous turns:",
    "## Conversation history ##", "## Context",
]
# A session judge sees every turn, so "previous" turns would mislabel them.
SESSION_HEADINGS = [h for h in CONTEXT_HEADINGS if "Previous" not in h]

PLACEHOLDER_RE = re.compile(r"<<[A-Z_]+>>|\{(?:context|assistant_turn|available_tools|tool_turn)\}")


# The output block. The eight space indents are part of the block.
COMPACT_OUTPUT = """The output should be a well-formatted JSON instance that conforms to the JSON schema below.
        As an example, for the schema {"properties": {"foo": {"title": "Foo", "description": "a list of strings", "type": "array", "items": {"type": "string"}}}, "required": ["foo"]}
        the object {"foo": ["bar", "baz"]} is a well-formatted instance of the schema. The object {"properties": {"foo": ["bar", "baz"]}} is not well-formatted.
        Here is the output JSON schema:

        ```
        <<SCHEMA>>
        ```

        Do not return any preamble or explanations, return only a pure JSON string surrounded by triple backticks (```)."""


def output_enum(scale: list[dict]) -> list:
    """What the judge must answer with. A numerical scale is keyed by its values, so there the answer
    is the number, not the label."""
    if all("value" in s for s in scale):
        return [s["value"] for s in scale]
    return [s["label"] for s in scale]


def render_compact(instructions: str, scale: list[dict]) -> str:
    """`{instructions}\n\n{score mapping}\n\n{output block}`."""
    numeric = all("value" in s for s in scale)
    mapping = {(s["value"] if numeric else s["label"]): s["definition"] for s in scale}
    values = list(mapping)
    options = ", ".join(str(v) if numeric else f"'{v}'" for v in values)
    schema = {
        "properties": {
            "reasoning": {"description": "step by step reasoning to derive the final score, using "
                                         "no more than 250 words", "title": "Reasoning", "type": "string"},
            "score": {"description": f"score should be one of {options}", "enum": values,
                      "title": "Score", "type": "float" if numeric else "string"},
        },
        "required": ["reasoning", "score"],
    }
    line = ", ".join(f"{k}: {v}" for k, v in mapping.items())
    return f"{instructions}\n\n{line}\n\n{COMPACT_OUTPUT.replace('<<SCHEMA>>', json.dumps(schema))}"


def presentation(rubric_id: str, level: str) -> dict:
    """Presentation axes beyond the generation spec, drawn from the rubric id so re-renders reproduce."""
    rng = random.Random(f"{rubric_id}|presentation-v2")
    rng.random()  # a retired axis, still drawn so the axes below keep their values
    return {
        "evidence_first": rng.random() < 0.35,
        "tools_first": level != "TRACE" and rng.random() < 0.5,
    }


def evidence_sections(level: str, tools_first: bool = False) -> list[tuple]:
    """EVIDENCE[level], optionally with the tool catalogue ahead of the conversation. The judged call
    or turn always comes last."""
    secs = list(EVIDENCE[level])
    names = [x[1] for x in secs]
    if tools_first and "available_tools" in names:
        ci, ti = names.index("context"), names.index("available_tools")
        secs[ci], secs[ti] = secs[ti], secs[ci]
    return secs


def build_instructions(task: str, level: str, context_heading: str | None = None,
                       evidence_first: bool = False, tools_first: bool = False) -> str:
    """The instruction prose with `{context}` style slots under headings. The scale is not
    included: `render_compact` appends it as one line."""
    body = [task.strip()]
    ch = context_heading or CONTEXT_HEADINGS[0]
    ev = []
    for heading, name in evidence_sections(level, tools_first):
        label = ch if name == "context" else f"## {heading}"
        ev += [label, f"{{{name}}}", ""]
    ev = ev[:-1]
    parts = ev + ["", *body] if evidence_first else body + ["", *ev]
    return "\n".join(parts)


NA_LABELS = ("N/A", "NA", "NOT APPLICABLE")


def normalize_scale(scale_raw: list, numeric: bool) -> list[dict] | None:
    """Clean a generated scale: label + definition (+ value for numeric), worst to best."""
    if not isinstance(scale_raw, list) or len(scale_raw) < 2:
        return None
    out = []
    for s in scale_raw:
        if not isinstance(s, dict) or not str(s.get("label", "")).strip():
            return None
        if str(s["label"]).strip().upper() in NA_LABELS:
            continue  # N/A is its own answer at annotation time, not a point on the scale
        item = {"label": str(s["label"]).strip(), "definition": str(s.get("definition", "")).strip()}
        if numeric:
            try:
                item["value"] = round(float(s["value"]), 4)
            except (KeyError, TypeError, ValueError):
                return None
        out.append(item)
    if len(out) < 2:
        return None
    if numeric and [x["value"] for x in out] == sorted((x["value"] for x in out), reverse=True):
        out.reverse()
    if len({x["label"] for x in out}) != len(out):
        return None
    return out


def scale_family(scale_type: str, n_levels: int) -> str:
    """The scale family a rubric belongs to, from its shape. Used by the scale family holdout."""
    if scale_type == "numerical":
        return f"numerical_{n_levels}"
    if n_levels == 2:
        return "binary"
    return f"wide_{n_levels}" if n_levels >= 10 else f"ordinal_{n_levels}"


def record(rubric_id: str, concept_id: str, concept: str, level: str, scale: list[dict],
           rendered_prompt: str, placeholders: list[str], task: str = "", domain: str = "general",
           language: str = "en", out_enum: list | None = None) -> dict:
    """One rubric library record. `output_enum` is written only when it differs from `score_enum`."""
    enum = [s["label"] for s in scale]
    r = {
        "rubric_id": rubric_id,
        "concept_id": concept_id,
        "concept": concept,
        "level": level,
        "domain": domain or "general",
        "language": language or "en",
        "scale_type": "numerical" if all("value" in s for s in scale) else "categorical",
        "n_levels": len(enum),
        "score_enum": enum,
    }
    if out_enum is not None and list(out_enum) != enum:
        r["output_enum"] = list(out_enum)
    r.update({"scale": scale, "task": task, "placeholders": placeholders,
              "rendered_prompt": rendered_prompt})
    return r


def render_record(rubric_id: str, concept: str, level: str, task: str, scale: list[dict],
                  spec: dict, concept_id: str | None = None) -> dict:
    """Turn one generated (task, scale) plus its presentation spec into a library record.

    `spec` is `generate.Spec.as_dict()`. It supplies the domain, language and context heading. A
    heading it lacks (`rerender` passes only domain and language) is drawn from the rubric id, so
    re-renders reproduce. The other presentation axes come from `presentation`.
    """
    rng = random.Random(rubric_id)
    # The draw sequence is part of the output, so every rubric renders the same way on every run.
    # The first draw is not used.
    if not spec.get("context_heading"):
        rng.randrange(2)
    context_heading = spec.get("context_heading") or rng.choice(
        SESSION_HEADINGS if level == "SESSION" else CONTEXT_HEADINGS)
    # A slot prompt may be filled with str.format(), so a literal brace would break it.
    debrace = str.maketrans("{}", "()")
    task = PLACEHOLDER_RE.sub("", task).strip().translate(debrace)
    scale = [{**x, "label": x["label"].translate(debrace),
              "definition": x["definition"].translate(debrace)} for x in scale]
    pres = presentation(rubric_id, level)
    instructions = build_instructions(task, level, context_heading=context_heading,
                                      evidence_first=pres["evidence_first"],
                                      tools_first=pres["tools_first"])
    return record(rubric_id, concept_id or rubric_id, concept, level, scale,
                  render_compact(instructions, scale), [n for _h, n in EVIDENCE[level]], task=task,
                  domain=spec.get("domain") or "general", language=spec.get("language") or "en",
                  out_enum=output_enum(scale))
