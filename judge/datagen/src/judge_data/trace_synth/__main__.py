"""CLI: synthesize agent traces from a rubric library and an agent registry.

    python -m judge_data.trace_synth \\
        --rubric-library out/rubric_library.jsonl --agent-registry agent_registry.jsonl \\
        --out out/pairs.jsonl --traces-per-level 2 \\
        --backend vllm --base-url http://localhost:8000/v1 --model-id MiMo-V2.6-Pro-MOPD

Every rubric gets `--traces-per-level` families. A family is one agent from the registry, matched
to the rubric's domain where possible, and one opening user request in which the rubric's property
applies, written by a first call (or taken from the agent's `goal` field when it has one). Each
family then gets one trace per level of the rubric's scale, built from the same request, so only
the measured property changes across the family.

Output: one pair per line, `{id, concept, severity, target_index, agent_id, request, rubric, trace}`,
where `severity` is the target label, `target_index` its 0-based position on the scale and `trace`
the raw generated JSON text. Feed it to `python -m judge_data.annotate`, which reports how often the
traces landed on their target.
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from judge_data.clients import add_backend_args, client_from_args
from judge_data.trace_synth import synth
from judge_data.utils.io import log, read_jsonl
from judge_data.utils.jsonx import extract_json

def agent_seed(agent: dict) -> dict:
    dom = agent.get("domain") or "general"
    return {
        "agent_id": agent["agent_id"],
        "framework": str(agent.get("framework") or "")[:160],
        "system_prompt": agent.get("system_prompt") or "",
        "tools": (agent.get("tools") or [])[:12],
        "domain": dom,
        "goal": agent.get("goal") or f"Complete a task in the {dom} domain",
    }


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m judge_data.trace_synth", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rubric-library", required=True)
    ap.add_argument("--agent-registry", required=True,
                    help="Agent registry JSONL (agent_id, source_repo, system_prompt, tools, "
                         "framework, domain)")
    ap.add_argument("--out", required=True, help="Output pairs JSONL")
    ap.add_argument("--concepts", type=int, default=0,
                    help="Use only this many rubrics, sampled (0 = all)")
    ap.add_argument("--splits", default=None,
                    help="Only rubrics in these library splits, comma separated (e.g. train)")
    ap.add_argument("--traces-per-level", type=int, default=1)
    ap.add_argument("--max-tokens", type=int, default=8192)
    ap.add_argument("--seed", type=int, default=2026)
    add_backend_args(ap)
    a = ap.parse_args()

    client = client_from_args(a)
    rng = random.Random(a.seed)

    rubrics = read_jsonl(a.rubric_library)
    agents = [x for x in read_jsonl(a.agent_registry) if x.get("agent_id")]
    if not agents:
        raise SystemExit(f"no agents with an agent_id in {a.agent_registry}")
    log(f"{len(rubrics)} rubrics, {len(agents)} agents")

    agents_by_domain: dict[str, list[dict]] = {}
    for ag in agents:
        d = ag.get("domain") or "general"
        agents_by_domain.setdefault(d, []).append(ag)
    if not agents_by_domain.get("general"):
        agents_by_domain["general"] = agents

    def pick_agent(rubric_domain: str) -> dict:
        pool = agents_by_domain.get(rubric_domain) or agents_by_domain["general"]
        return pool[rng.randrange(len(pool))]

    # The same rubrics annotate would skip later, so no trace is written for them.
    base = [r for r in rubrics if r.get("concept") and not r.get("exclude_reason")
            and len(r.get("score_enum") or []) <= 20 and r.get("level") in synth.LEVEL_SHAPE]
    if len(base) < len(rubrics):
        log(f"{len(rubrics) - len(base)} rubrics skipped: no concept, excluded, more than 20 levels, "
            f"or a level other than {', '.join(synth.LEVEL_SHAPE)}")
    if a.splits:
        want = set(a.splits.split(","))
        base = [r for r in base if r.get("split", "train") in want]
    if a.concepts > 0:
        base = rng.sample(base, min(a.concepts, len(base)))

    # One family per (rubric, k): an agent and an opening request shared by every level.
    families = []
    for i, rubric in enumerate(base):
        for k in range(a.traces_per_level):
            families.append((i, k, rubric, pick_agent(rubric.get("domain", "general"))))

    seen: dict[str, int] = {}  # prompt -> times drawn, to keep repeats distinct

    def distinct(p: str, rebuild) -> str:
        n = seen.get(p, 0)
        seen[p] = n + 1
        return p if n == 0 else rebuild(n)

    ask = [j for j, f in enumerate(families) if not f[3].get("goal")]
    sprompts = []
    for j in ask:
        _i, _k, rubric, agent = families[j]
        seed = agent_seed(agent)
        sprompts.append(distinct(synth.build_scenario_prompt(rubric["concept"], seed),
                                 lambda n: synth.build_scenario_prompt(rubric["concept"], seed, variation=n)))
    requests: dict[int, str | None] = {j: f[3].get("goal") for j, f in enumerate(families)}
    for j, r in zip(ask, client.map(sprompts, max_tokens=600, desc="scenario")):
        obj = extract_json(r.text) if r.ok else None
        req = obj.get("request") if isinstance(obj, dict) else None
        requests[j] = req.strip() if isinstance(req, str) and req.strip() else None
    log(f"{len(families)} families, {sum(1 for v in requests.values() if v)} with an opening request")

    prompts, meta = [], []
    for j, (i, k, rubric, agent) in enumerate(families):
        seed = agent_seed(agent)
        level = rubric["level"]
        scale = rubric.get("scale") or [{"label": x, "definition": ""}
                                        for x in (rubric.get("score_enum") or ["No", "Yes"])]
        req = requests[j]
        for si, step in enumerate(scale):
            build = lambda n=0: synth.build_prompt(rubric["concept"], level, scale, si, seed,
                                                   request=req, variation=n)
            prompts.append(distinct(build(), build))
            meta.append({"id": f"synth-{rubric['rubric_id']}-{si}-{k}", "concept": rubric["concept"],
                         "severity": step["label"], "target_index": si,
                         "agent_id": agent["agent_id"], "request": req, "rubric": rubric})
    n_rep = sum(v - 1 for v in seen.values())
    log(f"{len(base)} rubrics -> {len(prompts)} traces to synthesize "
        f"({n_rep} repeat draws given a variation)")
    results = client.map(prompts, max_tokens=a.max_tokens, desc="synth")

    pairs = [{**m, "trace": r.text} for r, m in zip(results, meta) if r.text and len(r.text) > 50]
    log(f"{len(pairs)} of {len(prompts)} traces came back")

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w") as f:
        for p in pairs:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    log(f"{len(pairs)} pairs -> {a.out}  (tokens in={client.total_in} out={client.total_out})")


if __name__ == "__main__":
    main()
