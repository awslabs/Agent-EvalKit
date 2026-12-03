"""Synthesis: build a trace that lands on a chosen level of a rubric's scale.

Matching can only use evidence that already exists, and it cannot make a trace score anywhere in
particular. This does the other thing: given a rubric, manufacture the evidence at a named level, so
one rubric yields a family of traces spanning its scale.

A family is one rubric, one agent and one user request. A first call writes the opening request, a
request in which the rubric's property clearly applies, and every level of the family starts from
it. Only the measured property changes across the family. Without that the model could learn that,
say, long traces score low rather than learning the rubric.

Each level prompt carries the rubric's whole scale, worst to best, with the definition of every
level, and names the level to land on. The generator therefore reads the same scale the judge will.

The level asked for is not the training label. Annotation judges every trace with the rubric's full
prompt, and that judgement is the target, so a trace that lands one level off is still a correctly
labelled example. `annotate` reports how often traces landed where they were aimed.
"""
from __future__ import annotations

import json


def coarse_bucket(index: int, n_levels: int) -> str:
    """Which part of the scale a level sits in, by its position from 0 (worst label) to 1 (best): the
    worst quarter, the middle, or the best quarter."""
    position = index / max(n_levels - 1, 1)
    if position <= 0.25:
        return "worst"
    if position >= 0.75:
        return "best"
    return "middle"


LEVEL_SHAPE = {
    "SESSION": ("a multi turn session between a user and the agent, 5 to 10 turns, with tool calls "
                "where the task needs them. Include back-and-forth clarification, follow-up "
                "questions, and iterative refinement"),
    "TRACE": ("a session of 3 to 6 turns, where the final assistant response is the thing "
              "worth judging. Include enough context turns to make the judgement meaningful"),
    "TOOL_CALL": ("a session of 3 to 5 turns, containing at least two tool calls with realistic "
                  "arguments and results. The LAST tool call in the session is the one being "
                  "judged and must carry the target score level. Earlier calls are ordinary "
                  "context. Make no tool call after it"),
}

SCENARIO_PROMPT = """Write the opening user message for a conversation with the agent below. The
conversation will be judged on one property, so the request must give that property a clear chance
to show.

## What a judge will score
{concept}

## The agent
- repository: {agent_id}
- domain: {domain}

### System prompt
{system_prompt}

### Tools available
{tools}

## Rules
- Write a concrete, realistic request this agent would plausibly receive, in the voice of its user.
- Keep it to one to three sentences and one task, the way a real user opens a conversation.
- The property above must clearly apply to the conversation that follows from it.
- Do not mention evaluation, rubrics or scoring.

Output a JSON object {{"request": "<the user's opening message>"}} and nothing else."""

PROMPT = """You are generating synthetic agent execution traces for training an evaluation model.

## What a judge will score
{concept}

## The rubric's scale, worst to best
{scale}

## The level this trace must land on
Level {k} of {n}, "{label}": {definition}

## The agent to simulate
- repository: {agent_id}
- framework: {framework}
- domain: {domain}

### System prompt
{system_prompt}

### Tools available
{tools}

## The scenario
{goal}

## Shape
Produce {shape}.

## Rules
- A judge reading the scale above should place this trace at level {k}, "{label}", and at no other
  level.
- Apart from what the property needs, keep the trace ordinary. Do not make it longer, shorter, or
  more dramatic than a normal trace.
- Use only the tools listed. Invent realistic argument values that fit the tool descriptions.
- Tool results should look like real tool output, including failures where the scenario calls for
  one.
- Write realistic agent prose. Do not mention levels, evaluation, rubrics or scoring anywhere in
  the trace.
- Aim for roughly {target_tokens} tokens of trace content in total.
- When you need a quotation mark inside a JSON string value, use a single quote. Never put a raw
  double quote inside a string value, because it breaks the JSON.

## Output
A JSON object:
{{"turns": [{{"user": "...", "reasoning": "...", "assistant": "...",
              "tool_calls": [{{"tool_name": "...", "arguments": {{...}}}}],
              "tool_results": [{{...}}]}}],
  "note": "one clause on how the trace lands at this level"}}

`reasoning` is the agent's own private thinking and may be empty. `tool_calls` and `tool_results`
may be empty lists on turns that make no calls, and must be the same length when present. Output
the JSON object and nothing else."""

GENERIC_GOAL = ("Pick a concrete request this agent would plausibly receive in which the property "
                "above clearly applies, so a judge has something to score.")


def _format_tools(tools: list) -> str:
    """Render tools for the prompt. Tools may be name strings or {"name", "description"} dicts."""
    if not tools:
        return "no tools"
    parts = []
    for t in tools[:12]:
        if isinstance(t, dict):
            name = t.get("name", "?")
            desc = t.get("description", "")
            if desc:
                parts.append(f"- {name}: {desc[:150]}")
            else:
                parts.append(f"- {name}")
        else:
            parts.append(f"- {t}")
    return "\n".join(parts)


VARIATION_NOTE = ("\n\nThis is variation {k} of this request. Other variations already exist, so "
                  "invent a different concrete task, user and conversation from them.")
FIXED_VARIATION_NOTE = ("\n\nThis is variation {k} of this trace. Other variations already exist with the "
                        "same opening message, so keep that message and vary how the conversation "
                        "unfolds after it.")


def scale_lines(scale: list[dict]) -> str:
    return "\n".join(f"{i + 1}. {x['label']}: {x.get('definition', '')}" for i, x in enumerate(scale))


def _agent_fields(seed: dict) -> dict:
    return {"agent_id": seed["agent_id"], "framework": str(seed.get("framework") or "")[:160],
            "system_prompt": str(seed.get("system_prompt") or "")[:500],
            "tools": _format_tools(seed.get("tools", [])), "domain": seed.get("domain", "general")}


def build_scenario_prompt(concept: str, seed: dict, variation: int = 0) -> str:
    """The first call of a family: an opening user request in which the property applies."""
    f = _agent_fields(seed)
    p = SCENARIO_PROMPT.format(concept=concept, agent_id=f["agent_id"], domain=f["domain"],
                               system_prompt=f["system_prompt"], tools=f["tools"])
    return p + (VARIATION_NOTE.format(k=variation + 1) if variation else "")


def build_prompt(concept: str, level: str, scale: list[dict], index: int, seed: dict,
                 request: str | None = None, target_tokens: int = 1600, variation: int = 0) -> str:
    """One level of a family. `request` is the family's opening user message, from the scenario call.
    Without one the generator is asked to pick a request itself.

    `variation` separates prompts that would otherwise be byte-identical, which happens whenever two
    families of one rubric draw the same agent and the same opening message. Variation 0 leaves the
    prompt unchanged."""
    f = _agent_fields(seed)
    goal = (f"The session opens with this user message, word for word:\n{request.strip()[:900]}"
            if request else GENERIC_GOAL)
    if variation:
        goal += (FIXED_VARIATION_NOTE if request else VARIATION_NOTE).format(k=variation + 1)
    target = scale[index]
    return PROMPT.format(
        concept=concept, scale=scale_lines(scale), k=index + 1, n=len(scale), label=target["label"],
        definition=target.get("definition", ""), goal=goal, shape=LEVEL_SHAPE[level],
        target_tokens=target_tokens, **f)


def to_trace(obj: dict, trace_id: str, seed: dict, concept_id: str, severity: str) -> dict | None:
    """Turn a generated object into the same normalised shape the matcher consumes."""
    turns_in = obj.get("turns")
    if not isinstance(turns_in, list) or not turns_in:
        return None
    turns, calls = [], []
    catalogue: set[str] = set()
    for ti, t in enumerate(turns_in):
        if not isinstance(t, dict):
            return None
        tc = t.get("tool_calls") or []
        trs = t.get("tool_results") or []
        if not isinstance(tc, list) or not isinstance(trs, list):
            return None
        # Generators sometimes emit a call as a list or string. Drop those, keeping each surviving
        # call aligned with its own result, so the renderer can assume every call is a dict.
        kept = [(c, trs[ci] if ci < len(trs) else None) for ci, c in enumerate(tc) if isinstance(c, dict)]
        tc = [c for c, _r in kept]
        trs = [r for _c, r in kept] if trs else []
        for ci, c in enumerate(tc):
            name = str(c.get("tool_name") or "")
            if name:
                catalogue.add(name)
            calls.append({"turn_index": ti, "call_index": ci, "tool_name": name,
                          "arguments": c.get("arguments"),
                          "tool_call_id": f"call_{ti}_{ci}",
                          "result": trs[ci] if ci < len(trs) else None})
        turns.append({"turn_index": ti, "user": str(t.get("user") or ""),
                      "reasoning": str(t.get("reasoning") or ""),
                      "assistant": str(t.get("assistant") or ""),
                      "tool_calls": tc, "tool_results": trs})
    if not any(t["assistant"] for t in turns):
        return None
    return {
        "trace_id": trace_id, "agent_id": seed["agent_id"], "framework": seed.get("framework", ""),
        "user_goal": str(seed.get("goal") or (turns[0]["user"] if turns else ""))[:2000],
        "turns": turns,
        "tool_catalogue": sorted(catalogue), "tool_calls": calls, "num_turns": len(turns),
        "target_labels": None, "primary_dim": None, "primary_class": None,
        "source": "rubric_driven_synthesis",
        "concept_id": concept_id, "constructed_severity": severity,
        "note": str(obj.get("note") or "")[:300],
    }
