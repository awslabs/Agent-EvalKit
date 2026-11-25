"""Decide which records are held out, and from what.

The rubric library decides which rubrics are held out: `rubric_build` writes `split` and
`holdout_axes` on every rubric, holding out whole concepts, scale families and languages. Both data
paths follow it, so a rubric the library holds out never reaches training by either path. Matching
adds the one cut a per rubric field cannot express, a held out trace.

  test_trace   Chosen by a hash of the trace id, over every trace in the records. Every record on a
               chosen trace is held out whatever its rubric, because a trace that appears in
               training is not an unseen trace. Matching only: a synthesized trace is written for
               one rubric, so the rubric cut already covers it.

  test         Every rubric the library held out, on concept, scale family or language.
               `--fold-lang-into-train` puts the rubrics held out only on language back into
               training on purpose. The language of each record stays in the slices, so the
               language probe can still be read on its own.

A record on a held out trace goes to test_trace whatever its rubric. The size of
each held out set is set where the library is built (`rubric_build --holdout-fraction`,
`--holdout-scale-families`, `--holdout-languages`).
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from judge_data.rubric_build.render import scale_family

# Traces are picked out of 10,000 buckets, so the cut is in hundredths of a percent.
TRACE_CUT = 500                     # 5.0 percent of the traces
RUBRIC_AXES = {"concept", "scale_family"}


def bucket(s: str, salt: str) -> int:
    return int(hashlib.md5(f"{s}:{salt}".encode()).hexdigest()[:8], 16) % 10000


def rubric_info(r: dict) -> dict:
    """The split relevant attributes of one library rubric."""
    return {
        "concept": r.get("concept_id"),
        "scale_family": scale_family(r.get("scale_type", ""), r.get("n_levels", 0)),
        "language": r.get("language") or "en", "domain": r.get("domain") or "general",
        "split": r.get("split", "train"), "holdout": set(r.get("holdout_axes") or []),
    }


def load_info(library_path: Path) -> dict[str, dict]:
    info = {}
    for line in Path(library_path).open():
        if line.strip():
            r = json.loads(line)
            info[r["rubric_id"]] = rubric_info(r)
    return info


def plan_from_info(info: dict[str, dict], trace_ids=(), trace_cut: int = TRACE_CUT) -> dict:
    """The rubric and trace sets that define each held out group."""
    test = {k: v for k, v in info.items() if v["split"] == "test"}
    lang_rubrics = {k for k, v in test.items() if "language" in v["holdout"]}
    # A test rubric with no recorded axis still stays out of train.
    axis_rubrics = {k for k, v in test.items() if v["holdout"] & RUBRIC_AXES or not v["holdout"]}
    return {
        "info": info, "test_lang_rubrics": lang_rubrics, "test_axis_rubrics": axis_rubrics,
        "test_traces": {t for t in trace_ids if bucket(t, "tracesplit") < trace_cut},
        "held_langs": {v["language"] for k, v in test.items() if k in lang_rubrics},
        "held_concepts": {v["concept"] for v in test.values() if "concept" in v["holdout"]},
        "held_families": {v["scale_family"] for v in test.values() if "scale_family" in v["holdout"]},
    }


def plan(library_path: Path, trace_ids: set[str], trace_cut: int = TRACE_CUT) -> dict:
    return plan_from_info(load_info(library_path), trace_ids, trace_cut)


def assign(meta: dict, p: dict, fold_lang_into_train: bool = False) -> str:
    """Which split one record belongs to: test_trace, test or train."""
    if meta.get("trace_id") in p["test_traces"]:
        return "test_trace"
    rid = meta["rubric_id"]
    if rid in p["test_axis_rubrics"] or (rid in p["test_lang_rubrics"] and not fold_lang_into_train):
        return "test"
    return "train"


def check(records: list[dict], p: dict, fold_lang_into_train: bool = False) -> list[str]:
    """Contamination checks. Each states a guarantee the split claims to provide.

    These are assertions rather than diagnostics. A split whose guarantee silently fails is worse
    than no split, because every number measured on it reads as generalisation when it is
    memorisation. Concept, language and scale family come from the library via `p["info"]`, so a
    record needs only `rubric_id`, `trace_id` and `split` in its meta.
    """
    problems = []
    info = p["info"]
    train_traces, train_rubrics, train_langs, train_concepts, train_families = (
        set(), set(), set(), set(), set())
    for r in records:
        m = r["meta"]
        if m["split"] != "train":
            continue
        v = info.get(m.get("rubric_id")) or {}
        train_traces.add(m.get("trace_id"))
        train_rubrics.add(m.get("rubric_id"))
        train_langs.add(v.get("language") or "en")
        train_concepts.add(v.get("concept"))
        train_families.add(v.get("scale_family"))

    bad = train_traces & p["test_traces"]
    if bad:
        problems.append(f"{len(bad)} held out traces also appear in train")
    held_rubrics = p["test_axis_rubrics"] | (set() if fold_lang_into_train else p["test_lang_rubrics"])
    bad = train_rubrics & held_rubrics
    if bad:
        problems.append(f"{len(bad)} held out rubrics also appear in train")

    # A held out language must not be in train at all, otherwise the probe measures nothing. Folding the
    # language back into train (--fold-lang-into-train) gives that probe up on purpose.
    bad = set() if fold_lang_into_train else p["held_langs"] & train_langs
    if bad:
        problems.append(f"held out language(s) {sorted(bad)} appear in train")

    # A held out value must be wholly absent from train, whichever rubric would carry it in.
    bad = p["held_concepts"] & train_concepts
    if bad:
        problems.append(f"{len(bad)} held out concepts also appear in train, "
                        f"for example {sorted(bad)[:3]}")
    bad = p["held_families"] & train_families
    if bad:
        problems.append(f"held out scale families {sorted(bad)} also appear in train")
    return problems


def report(records: list[dict]) -> None:
    levels = ("SESSION", "TRACE", "TOOL_CALL")
    per = defaultdict(Counter)
    for r in records:
        per[r["meta"]["split"]][r["meta"]["level"]] += 1
    tot_by = Counter()
    for c in per.values():
        tot_by.update(c)
    print(f"\n  {'split':12s} {'total':>9s} " + " ".join(f"{lv:>14s}" for lv in levels))
    for sp in ("train", "test_trace", "test"):
        c = per.get(sp)
        if not c:
            continue
        cells = " ".join(f"{c[lv]:8,d} {100*c[lv]/max(tot_by[lv],1):4.1f}%" for lv in levels)
        print(f"  {sp:12s} {sum(c.values()):9,d} {cells}")
    held = sum(sum(c.values()) for sp, c in per.items() if sp != "train")
    tot = sum(tot_by.values())
    print(f"  held out in total: {held:,} of {tot:,} ({100 * held / max(tot, 1):.1f}%)")
