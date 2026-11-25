"""Output contract variants of library rubrics. Pure logic, no LLM.

Each variant is the base rubric with its output block rewritten into one of the output contracts in
`annotate.contracts` (`score_only`, `verdict_fenced`, `verdict_bare`, `score_first`, `keyvalue`,
`xml`), while the evaluation criteria stay identical. `native` is the base rubric itself.

These are library level variants: each one is a separate rubric record with its own id
(`<rubric_id>#<contract>`, the base keeps its id) in the library record schema. `annotate` already
applies the same contracts at annotation time without multiplying the library, and that is what the
recipe uses. Use this when an evaluation harness needs a rubric file per contract.

    python -m judge_data.rubric_build.variants --library rubric_library.jsonl \\
        --out rubric_library.variants.jsonl [--variants native,score_first,xml]
"""
from __future__ import annotations

from judge_data.annotate import contracts

CONTRACTS = contracts.CONTRACTS


def format_variants(rubric: dict, variant_ids: list[str] | None = None) -> list[dict]:
    """Return one rubric per requested contract. A contract the prompt cannot take is skipped."""
    enum = rubric.get("output_enum") or rubric.get("score_enum") or []
    results = []
    for vid in variant_ids or CONTRACTS:
        if vid not in CONTRACTS:
            continue
        prompt = contracts.apply(rubric.get("rendered_prompt", ""), vid, enum)
        if prompt is None:
            continue
        new = dict(rubric, rendered_prompt=prompt)
        if vid != "native":
            new["rubric_id"] = f"{rubric.get('rubric_id', '')}#{vid}"
        results.append(new)
    return results


def main() -> None:
    import argparse

    from judge_data.rubric_build.assemble import write_corpus
    from judge_data.utils.io import read_jsonl

    ap = argparse.ArgumentParser(prog="python -m judge_data.rubric_build.variants", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--library", required=True, help="Rubric library JSONL")
    ap.add_argument("--out", required=True, help="Output JSONL with every variant of every rubric")
    ap.add_argument("--variants", default=None,
                    help=f"Comma separated subset of: {','.join(CONTRACTS)} (default: all)")
    ap.add_argument("--skip-no-task", action="store_true",
                    help="Copy rubrics without task prose as they are")
    a = ap.parse_args()
    vids = a.variants.split(",") if a.variants else None
    bad = set(vids or []) - set(CONTRACTS)
    if bad:
        raise SystemExit(f"unknown variants {sorted(bad)}")
    out = []
    for r in read_jsonl(a.library):
        if a.skip_no_task and not r.get("task"):
            out.append(r)
            continue
        out.extend(format_variants(r, vids))
    write_corpus(out, a.out)
    print(f"{len(out)} rubric records -> {a.out}")


if __name__ == "__main__":
    main()
