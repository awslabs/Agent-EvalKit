import random

import pytest

from judge_data.rubric_build import assemble, generate, render, validate

SCALE = [{"label": "Bad", "definition": "clearly bad"}, {"label": "Good", "definition": "clearly good"}]
NUM_SCALE = [{"label": "Low", "definition": "low", "value": 0.0},
             {"label": "High", "definition": "high", "value": 1.0}]


@pytest.mark.parametrize("level", ["SESSION", "TRACE", "TOOL_CALL"])
@pytest.mark.parametrize("rid", ["r1", "r2", "r3", "r4", "r5", "r6"])
def test_render_record_slots_match_level(level, rid):
    spec = generate.sample_spec(random.Random(rid), level).as_dict()
    r = render.render_record(rid, "a concept", level, "Judge the thing.", SCALE, spec)
    assert validate.check_schema(r) == []
    assert r["placeholders"] == [n for _h, n in render.EVIDENCE[level]]
    for _h, name in render.EVIDENCE[level]:
        assert "{" + name + "}" in r["rendered_prompt"]
    assert "<<" not in r["rendered_prompt"] and "IMPORTANT" not in r["rendered_prompt"]
    assert set(r) <= set(assemble.LIBRARY_FIELDS)
    assert "output_enum" not in r  # categorical scale, so the answer is the label


def test_rerender_reproduces_a_fresh_build():
    # A spec's own heading is not used, so rerender (which passes only domain and language) matches.
    spec = {**generate.sample_spec(random.Random(2), "SESSION").as_dict(), "context_heading": "## User Prompt"}
    fresh = render.render_record("h1", "c", "SESSION", "t", SCALE, spec)
    again = render.render_record("h1", "c", "SESSION", "t", SCALE, {"domain": spec["domain"],
                                                                     "language": spec["language"]})
    assert fresh["rendered_prompt"] == again["rendered_prompt"]
    assert "## User Prompt" not in fresh["rendered_prompt"] and "Previous" not in fresh["rendered_prompt"]


def test_render_is_deterministic():
    spec = generate.sample_spec(random.Random(1), "TRACE").as_dict()
    a = render.render_record("same", "c", "TRACE", "t", SCALE, spec)
    b = render.render_record("same", "c", "TRACE", "t", SCALE, spec)
    assert a == b


def test_literal_braces_become_parentheses():
    r = render.render_record("b0", "c", "TRACE", "Return {x} as is.", SCALE, {})
    assert "Return (x) as is." in r["rendered_prompt"] and validate.check_schema(r) == []


def test_evidence_order_varies():
    firsts = {render.render_record(f"x{i}", "c", "TRACE", "t", SCALE, {})["rendered_prompt"]
              .startswith("t") for i in range(30)}
    assert firsts == {True, False}


def test_numeric_answers_by_value():
    assert render.output_enum(NUM_SCALE) == [0.0, 1.0]
    assert render.output_enum(SCALE) == ["Bad", "Good"]
    p = render.render_compact("Judge it.\n{context}", NUM_SCALE)
    assert "0.0: low, 1.0: high" in p and '"type": "float"' in p
    r = render.render_record("n0", "c", "TRACE", "t", NUM_SCALE, {})
    assert r["output_enum"] == [0.0, 1.0] and r["scale_type"] == "numerical"


def test_normalize_scale():
    assert render.normalize_scale([{"label": "a"}], False) is None
    assert render.normalize_scale([{"label": "a"}, {"label": "a"}], False) is None
    rev = render.normalize_scale([{"label": "hi", "value": 1}, {"label": "lo", "value": 0}], True)
    assert [x["label"] for x in rev] == ["lo", "hi"]
    assert render.normalize_scale([{"label": "a"}, {"label": "b", "value": "x"}], True) is None
    na = render.normalize_scale([{"label": "bad"}, {"label": "good"}, {"label": "N/A"}], False)
    assert [x["label"] for x in na] == ["bad", "good"]
    assert render.normalize_scale([{"label": "bad"}, {"label": "n/a"}], False) is None


def test_specs_for_concept_vary_and_pin_domain():
    specs = generate.sample_specs_for_concept(random.Random(3), "TRACE", k=4, domain="legal")
    assert {s.domain for s in specs} == {"legal"}
    assert len({s.scale_family for s in specs}) >= 3
