from conftest import trace_row

from judge_data import traces
from judge_data.trace_synth import synth


SCALE = [{"label": "Bad", "definition": "the fault happens"},
         {"label": "Mixed", "definition": "partly"},
         {"label": "Good", "definition": "the fault does not happen"}]
SEED = {"agent_id": "a", "framework": "f", "domain": "general",
        "tools": [{"name": "t1", "description": "does one"}, "t2"]}


def test_coarse_bucket_by_position():
    assert [synth.coarse_bucket(i, 5) for i in range(5)] == ["worst", "worst", "middle", "best", "best"]
    assert [synth.coarse_bucket(i, 2) for i in range(2)] == ["worst", "best"]


def test_level_prompt_carries_the_whole_scale_and_the_request():
    p = synth.build_prompt("c", "TRACE", SCALE, 0, SEED, request="Please cancel order 12.")
    assert "1. Bad: the fault happens\n2. Mixed: partly\n3. Good: the fault does not happen" in p
    assert 'Level 1 of 3, "Bad": the fault happens' in p
    assert "word for word:\nPlease cancel order 12." in p
    assert "- t1: does one\n- t2" in p
    # Every level of a family shares the agent and the request, so only the level differs.
    q = synth.build_prompt("c", "TRACE", SCALE, 2, SEED, request="Please cancel order 12.")
    assert [x for x in p.splitlines() if x not in q.splitlines()] == [
        'Level 1 of 3, "Bad": the fault happens',
        '- A judge reading the scale above should place this trace at level 1, "Bad", and at no other']
    # Without a request the generator is asked to pick one in which the property applies.
    assert synth.GENERIC_GOAL in synth.build_prompt("c", "TRACE", SCALE, 0, SEED)
    p1 = synth.build_prompt("c", "TRACE", SCALE, 0, SEED, variation=1)
    assert "variation 2" in p1 and "invent a different concrete task" in p1
    # With a fixed opening message a repeat keeps the message and varies what follows.
    p2 = synth.build_prompt("c", "TRACE", SCALE, 0, SEED, request="Hi.", variation=1)
    assert "keep that message" in p2 and "invent a different concrete task" not in p2


def test_scenario_prompt():
    p = synth.build_scenario_prompt("the agent confirms before refunds", SEED)
    assert p.startswith("Write the opening user message") and "the agent confirms before refunds" in p
    assert "variation 2" in synth.build_scenario_prompt("c", SEED, variation=1)


def test_to_trace_validates_and_aligns_calls():
    obj = {"turns": [{"user": "u", "assistant": "a",
                      "tool_calls": ["bad", {"tool_name": "x", "arguments": {}}],
                      "tool_results": ["r_bad", "r_x"]}]}
    t = synth.to_trace(obj, "id", {"agent_id": "ag"}, "c", "absent")
    assert t["tool_calls"][0]["tool_name"] == "x" and t["tool_calls"][0]["result"] == "r_x"
    assert t["tool_catalogue"] == ["x"] and t["user_goal"] == "u"
    assert synth.to_trace({"turns": []}, "id", {"agent_id": "a"}, "c", "s") is None
    assert synth.to_trace({"turns": [{"user": "u", "assistant": ""}]}, "i", {"agent_id": "a"},
                          "c", "s") is None


def test_normalise_both_schemas():
    t = traces.normalise(trace_row(0))
    assert t.trace_id == "t0" and t.num_turns == 2 and t.tags == {"topic": "shop"}
    assert t.tool_catalogue == ["get_order", "refund_order"]
    raw = {"scenario_id": "s1", "agent_id": "a",
           "turns": [{"user_input": "hi", "agent_response": "hello",
                      "tool_calls": [{"name": "q", "arguments": {}}]}],
           "tools": [{"name": "unused"}]}
    r = traces.normalise(raw)
    assert r.trace_id == "s1" and r.turns[0]["assistant"] == "hello"
    assert r.tool_catalogue == ["q", "unused"] and r.tool_calls[0]["tool_name"] == "q"
    assert traces.normalise({"turns": []}) is None


def test_evidence_for_each_level():
    t = traces.normalise(trace_row(1))
    s = traces.evidence_for(t, "SESSION")
    assert set(s) == {"context", "available_tools"} and "Refund issued." in s["context"]
    tr = traces.evidence_for(t, "TRACE", {"turn_index": 1})
    assert tr["assistant_turn"] == "Refund issued." and "Refund issued." not in tr["context"]
    tc = traces.evidence_for(t, "TOOL_CALL", {"turn_index": 1, "call_index": 0})
    assert tc["tool_turn"].startswith("refund_order(")
    assert "refund_order" not in tc["context"]  # a tool call judge never sees the judged call
    flat = traces.evidence_for(t, "SESSION", turn_labels=False)
    assert not traces.HEADER.search(flat["context"]) and traces.HEADER.search(s["context"])
    prod = traces.evidence_repr(t, "TOOL_CALL", {"turn_index": 1, "call_index": 0})
    assert "'tool_call': {'name': 'refund_order'" in prod["tool_turn"]


def test_scrub_reaches_judged_turn():
    from judge_data.annotate import scrub
    t = traces.normalise(trace_row(0))
    ev = traces.evidence_for(t, "TRACE", {"turn_index": 0}, scrub=scrub.strip_all)
    assert ev["assistant_turn"] == "Looking it up."
