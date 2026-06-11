"""Tests for organ-persona-seed-predicates.

Two layers:
  - decide() per-op semantics, ported 1:1 from the source predicate atoms in
    app/services/persona_seed_predicates.py (including every defensive guard).
  - check_ports.py invariants, negative-tested by mutating ports/organ in a
    temp copy and asserting the checker exits non-zero.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import organ  # noqa: E402


def _out(state):
    return organ.decide(state)["output"]


# ---------------------------------------------------------------------------
# op = queue_empty  (mirrors is_pending_queue_empty)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("count,expected", [
    (0, True),
    (1, False),
    (5, False),
    (-1, False),      # negative → safe False
    (None, False),    # None → safe False
])
def test_queue_empty_ints(count, expected):
    assert _out({"op": "queue_empty", "pending_count": count}) == {"is_empty": expected}


def test_queue_empty_rejects_bool():
    # bool subclasses int — must NOT be treated as 0/1.
    assert _out({"op": "queue_empty", "pending_count": False}) == {"is_empty": False}
    assert _out({"op": "queue_empty", "pending_count": True}) == {"is_empty": False}


def test_queue_empty_rejects_non_int():
    assert _out({"op": "queue_empty", "pending_count": "0"}) == {"is_empty": False}
    assert _out({"op": "queue_empty", "pending_count": 0.0}) == {"is_empty": False}


def test_queue_empty_missing_count():
    assert _out({"op": "queue_empty"}) == {"is_empty": False}


# ---------------------------------------------------------------------------
# op = promote_backlog  (mirrors should_promote_backlog)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("live,target,expected", [
    (0, 25, True),
    (24, 25, True),
    (25, 25, False),     # not strictly below
    (30, 25, False),
    (7, 10, True),
])
def test_promote_backlog(live, target, expected):
    assert _out({"op": "promote_backlog", "live_depth": live, "target_depth": target}) == {
        "should_promote": expected
    }


def test_promote_backlog_default_target():
    # default target_depth = 25
    assert _out({"op": "promote_backlog", "live_depth": 10}) == {"should_promote": True}
    assert _out({"op": "promote_backlog", "live_depth": 25}) == {"should_promote": False}


@pytest.mark.parametrize("live", [None, True, "5", 5.0, -1])
def test_promote_backlog_bad_live_depth(live):
    assert _out({"op": "promote_backlog", "live_depth": live}) == {"should_promote": False}


@pytest.mark.parametrize("target", [True, "25", 0, -3])
def test_promote_backlog_bad_target(target):
    assert _out({"op": "promote_backlog", "live_depth": 1, "target_depth": target}) == {
        "should_promote": False
    }


# ---------------------------------------------------------------------------
# op = capacity_target_depth  (mirrors capacity_target_depth)
# ---------------------------------------------------------------------------

def test_capacity_basic():
    assert _out({"op": "capacity_target_depth", "active_slots": 12}) == {"target_depth": 36}


def test_capacity_floor():
    # small fleet clamps up to floor
    assert _out({"op": "capacity_target_depth", "active_slots": 2}) == {"target_depth": 25}


def test_capacity_ceiling():
    assert _out({"op": "capacity_target_depth", "active_slots": 1000}) == {"target_depth": 200}


def test_capacity_custom_params():
    assert _out({
        "op": "capacity_target_depth", "active_slots": 4,
        "items_per_slot": 5, "floor": 10, "ceiling": 100
    }) == {"target_depth": 20}


@pytest.mark.parametrize("slots", [None, True, "8", 8.0, -1])
def test_capacity_bad_active_slots_returns_floor(slots):
    assert _out({"op": "capacity_target_depth", "active_slots": slots}) == {"target_depth": 25}


def test_capacity_bad_params_reset_to_defaults():
    # bad items_per_slot/floor/ceiling fall back to 3/25/200
    assert _out({
        "op": "capacity_target_depth", "active_slots": 12,
        "items_per_slot": 0, "floor": -5, "ceiling": 2
    }) == {"target_depth": 36}


# ---------------------------------------------------------------------------
# op = persona_fires_on_empty  (mirrors persona_should_fire_on_empty)
# ---------------------------------------------------------------------------

def test_persona_fires_both_conditions():
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": True,
        "persona_config": {"fires_on_empty_queue": True}
    }) == {"should_fire": True}


def test_persona_fires_queue_not_empty():
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": False,
        "persona_config": {"fires_on_empty_queue": True}
    }) == {"should_fire": False}


def test_persona_fires_not_opted_in():
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": True,
        "persona_config": {"fires_on_empty_queue": False}
    }) == {"should_fire": False}
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": True, "persona_config": {}
    }) == {"should_fire": False}


@pytest.mark.parametrize("qe", [1, "true", "True", None])
def test_persona_fires_strict_queue_empty_identity(qe):
    # only literal True clears the gate
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": qe,
        "persona_config": {"fires_on_empty_queue": True}
    }) == {"should_fire": False}


@pytest.mark.parametrize("flag", ["true", 1, "yes"])
def test_persona_fires_strict_flag_identity(flag):
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": True,
        "persona_config": {"fires_on_empty_queue": flag}
    }) == {"should_fire": False}


def test_persona_fires_none_config():
    assert _out({
        "op": "persona_fires_on_empty", "queue_empty": True, "persona_config": None
    }) == {"should_fire": False}


# ---------------------------------------------------------------------------
# op = normalize_tenant_key_requirement  (mirrors normalize_tenant_api_key_requirement)
# ---------------------------------------------------------------------------

def test_normalize_valid():
    out = _out({
        "op": "normalize_tenant_key_requirement",
        "persona_config": {"requires_tenant_api_key": {
            "tenant_slug": "  yourpropertyzone  ", "scopes": ["a", "b"]
        }}
    })
    assert out == {"requirement": {"tenant_slug": "yourpropertyzone", "scopes": ["a", "b"]}}


def test_normalize_coerces_scopes_to_str():
    out = _out({
        "op": "normalize_tenant_key_requirement",
        "persona_config": {"requires_tenant_api_key": {"tenant_slug": "t", "scopes": [1, 2]}}
    })
    assert out == {"requirement": {"tenant_slug": "t", "scopes": ["1", "2"]}}


def test_normalize_missing_scopes_defaults_empty():
    out = _out({
        "op": "normalize_tenant_key_requirement",
        "persona_config": {"requires_tenant_api_key": {"tenant_slug": "t"}}
    })
    assert out == {"requirement": {"tenant_slug": "t", "scopes": []}}


@pytest.mark.parametrize("config", [
    None,
    {},
    {"requires_tenant_api_key": "nope"},
    {"requires_tenant_api_key": {"tenant_slug": ""}},
    {"requires_tenant_api_key": {"tenant_slug": "   "}},
    {"requires_tenant_api_key": {"tenant_slug": 5}},
    {"requires_tenant_api_key": {"scopes": ["a"]}},  # no tenant_slug
])
def test_normalize_returns_none(config):
    assert _out({"op": "normalize_tenant_key_requirement", "persona_config": config}) == {
        "requirement": None
    }


# ---------------------------------------------------------------------------
# op = seed_blocked_on_missing_key  (mirrors seed_blocked_on_missing_tenant_key)
# ---------------------------------------------------------------------------

def test_blocked_requirement_and_no_key():
    assert _out({
        "op": "seed_blocked_on_missing_key",
        "requirement": {"tenant_slug": "t", "scopes": []}, "key_present": False
    }) == {"blocked": True}


def test_blocked_requirement_with_key():
    assert _out({
        "op": "seed_blocked_on_missing_key",
        "requirement": {"tenant_slug": "t", "scopes": []}, "key_present": True
    }) == {"blocked": False}


def test_blocked_no_requirement():
    assert _out({
        "op": "seed_blocked_on_missing_key", "requirement": None, "key_present": False
    }) == {"blocked": False}


@pytest.mark.parametrize("kp", [1, "true", None])
def test_blocked_strict_key_present_identity(kp):
    # only literal True clears the block
    assert _out({
        "op": "seed_blocked_on_missing_key",
        "requirement": {"tenant_slug": "t"}, "key_present": kp
    }) == {"blocked": True}


# ---------------------------------------------------------------------------
# error / fail-safe path
# ---------------------------------------------------------------------------

def test_unknown_op():
    result = organ.decide({"op": "frobnicate"})
    assert set(result["output"].keys()) == {"error"}
    assert result["self_metric"]["confidence"] == 0.0
    assert result["self_metric"]["decision_path"] == "error_fallback"


def test_missing_op():
    result = organ.decide({})
    assert "error" in result["output"]


def test_non_dict_state():
    result = organ.decide("not a dict")
    assert "error" in result["output"]
    assert result["self_metric"]["confidence"] == 0.0


def test_envelope_shape_present_on_every_op():
    for state in [
        {"op": "queue_empty", "pending_count": 0},
        {"op": "promote_backlog", "live_depth": 1},
        {"op": "capacity_target_depth", "active_slots": 4},
        {"op": "persona_fires_on_empty", "queue_empty": True, "persona_config": {}},
        {"op": "normalize_tenant_key_requirement", "persona_config": None},
        {"op": "seed_blocked_on_missing_key", "requirement": None, "key_present": True},
        {"op": "bogus"},
    ]:
        r = organ.decide(state)
        assert set(r.keys()) == {"output", "rationale", "self_metric"}
        assert isinstance(r["output"], dict) and r["output"]
        assert isinstance(r["rationale"], str)
        assert "confidence" in r["self_metric"]
        assert "decision_path" in r["self_metric"]


# ---------------------------------------------------------------------------
# check_ports.py — positive
# ---------------------------------------------------------------------------

def _run_check_ports(root):
    return subprocess.run(
        [sys.executable, os.path.join(root, "check_ports.py")],
        capture_output=True, text=True,
    )


def test_check_ports_passes_on_repo():
    r = _run_check_ports(HERE)
    assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"


def test_committed_samples_outputs_are_declared():
    ports = json.load(open(os.path.join(HERE, "ports.json")))
    declared = {o["name"] for o in ports["outputs"]}
    sample_dir = os.path.join(HERE, "samples")
    produced = set()
    for fn in os.listdir(sample_dir):
        if fn.endswith(".json"):
            payload = json.load(open(os.path.join(sample_dir, fn)))
            produced |= set(organ.decide(payload["state"]).get("output", {}).keys())
    assert produced <= declared
    # union-coverage: every declared output is exercised by a sample
    assert declared <= produced


def test_declared_inputs_match_state_get_keys():
    ports = json.load(open(os.path.join(HERE, "ports.json")))
    declared = {i["name"] for i in ports["inputs"]}
    import check_ports
    assert declared == check_ports._state_get_keys_in_organ()


# ---------------------------------------------------------------------------
# check_ports.py — negative (mutate a temp copy, expect non-zero exit)
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_organ():
    d = tempfile.mkdtemp()
    for fn in ("organ.py", "ports.json", "types.json", "check_ports.py"):
        shutil.copy(os.path.join(HERE, fn), os.path.join(d, fn))
    shutil.copytree(os.path.join(HERE, "samples"), os.path.join(d, "samples"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_check_ports_fails_on_bad_type(tmp_organ):
    p = os.path.join(tmp_organ, "ports.json")
    ports = json.load(open(p))
    ports["inputs"][0]["type"] = "not_a_real_type"
    json.dump(ports, open(p, "w"))
    assert _run_check_ports(tmp_organ).returncode != 0


def test_check_ports_fails_on_undeclared_input(tmp_organ):
    p = os.path.join(tmp_organ, "ports.json")
    ports = json.load(open(p))
    ports["inputs"] = [i for i in ports["inputs"] if i["name"] != "pending_count"]
    json.dump(ports, open(p, "w"))
    # organ still reads state.get("pending_count") → undeclared → fail
    assert _run_check_ports(tmp_organ).returncode != 0


def test_check_ports_fails_on_unread_declared_input(tmp_organ):
    p = os.path.join(tmp_organ, "ports.json")
    ports = json.load(open(p))
    ports["inputs"].append({"name": "phantom_input", "type": "string", "required": False})
    json.dump(ports, open(p, "w"))
    assert _run_check_ports(tmp_organ).returncode != 0


def test_check_ports_fails_on_undeclared_output(tmp_organ):
    p = os.path.join(tmp_organ, "ports.json")
    ports = json.load(open(p))
    ports["outputs"] = [o for o in ports["outputs"] if o["name"] != "is_empty"]
    json.dump(ports, open(p, "w"))
    # sample 01 produces is_empty → now undeclared → fail
    assert _run_check_ports(tmp_organ).returncode != 0


def test_check_ports_fails_on_uncovered_declared_output(tmp_organ):
    p = os.path.join(tmp_organ, "ports.json")
    ports = json.load(open(p))
    ports["outputs"].append({"name": "phantom_output", "type": "boolean"})
    json.dump(ports, open(p, "w"))
    # no sample produces phantom_output → fail
    assert _run_check_ports(tmp_organ).returncode != 0


def test_check_ports_fails_on_malformed_ports(tmp_organ):
    open(os.path.join(tmp_organ, "ports.json"), "w").write("{ not json")
    assert _run_check_ports(tmp_organ).returncode != 0
