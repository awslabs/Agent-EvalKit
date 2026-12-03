"""Rubric conditioned trace synthesis.

Given a rubric, generate a family of agent traces, one per level of its scale, that share one agent
profile (system prompt and tools) and one opening user request, so only the judged behaviour changes.

- synth: the scenario and level prompts, and parsing a generated trace into the normalised shape

The normalised Trace schema and evidence rendering live in `judge_data.traces`, shared with
`rubric_trace_match` and `annotate`.

CLI: `python -m judge_data.trace_synth`.
"""
