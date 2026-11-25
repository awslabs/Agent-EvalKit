from judge_data.annotate import render as fill_render
from judge_data.rubric_build import render, variants


def _rubrics():
    """One rubric in each layout: `{context}` slots and `<<MARKER>>` sections."""
    scale = [{"label": "No", "definition": "n"}, {"label": "Yes", "definition": "y"}]
    recs = [render.render_record(f"r{i}", "c", "TRACE", "Judge.", scale, {}) for i in range(20)]
    return [next(r for r in recs if "<<" not in r["rendered_prompt"]),
            next(r for r in recs if "<<" in r["rendered_prompt"])]


def test_every_contract_keeps_criteria_and_slots():
    for base in _rubrics():
        rid = base["rubric_id"]
        out = variants.format_variants(base)
        assert [v["rubric_id"] for v in out] == [rid] + [f"{rid}#{k}" for k in variants.CONTRACTS[1:]]
        for v in out:
            assert "Judge." in v["rendered_prompt"]
            assert fill_render.unfillable(v) == set()
            assert set(fill_render.PLACEHOLDER_RE.findall(v["rendered_prompt"])) == \
                set(fill_render.PLACEHOLDER_RE.findall(base["rendered_prompt"]))


def test_contracts_rewrite_the_output_block():
    by = {v["rubric_id"].partition("#")[2] or "native": v["rendered_prompt"]
          for v in variants.format_variants(_rubrics()[0])}
    assert "<score>one of 'No' or 'Yes'</score>" in by["xml"]
    assert "Score: <one of 'No' or 'Yes'>" in by["keyvalue"]
    assert '"verdict"' in by["verdict_bare"] and "```" not in by["verdict_bare"].split("Here is the output")[1]
    assert '"reasoning"' not in by["score_only"].split("Here is the output")[1]


def test_unknown_variant_skipped():
    assert variants.format_variants(_rubrics()[0], ["nope"]) == []
