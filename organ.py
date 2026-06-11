#!/usr/bin/env python3
"""
Persona Seed-Predicates Organ — extracted decision logic from discovery-engine.

A pure, multi-operation decider that bundles the typed predicate atoms that gate
the persona-seed empty-queue fast path (Stream 33). Each atom answers one
question — is the queue empty? should we promote a backlog item? what live-queue
depth should the fleet target? should this persona fire on an empty queue? is a
persona blocked because a required tenant API key is missing? — and the spine
(the caller) composes them around the IO it owns.

The original service (``app/services/persona_seed_predicates.py``) interleaves
two concerns:
  1. PURE DECIDE — typed predicate atoms: ``inputs → declared, checkable output``.
  2. IO WRAPPERS — ``_count_pending_local_cron_work_items``,
     ``_count_active_worker_slots``, ``_tenant_api_key_present`` query the DB.

This organ is the pure DECIDE half. The spine performs the counts / key lookups
and hands the resulting scalars in via ``state``. The organ never touches the DB
or the network.

Contract — dispatch on ``state["op"]``:

  op = "queue_empty"
    INPUT  : {"pending_count": int}
    OUTPUT : {"is_empty": bool}
    Mirrors ``is_pending_queue_empty``. True iff pending_count is exactly 0.
    Defensive: None / non-int / bool / negative → False (closes the fast path).

  op = "promote_backlog"
    INPUT  : {"live_depth": int, "target_depth": int = 25}
    OUTPUT : {"should_promote": bool}
    Mirrors ``should_promote_backlog``. True iff live_depth < target_depth.
    Defensive: bad live_depth / target_depth → False (never over-promote).

  op = "capacity_target_depth"
    INPUT  : {"active_slots": int, "items_per_slot": int = 3,
              "floor": int = 25, "ceiling": int = 200}
    OUTPUT : {"target_depth": int}
    Mirrors ``capacity_target_depth``. clamp(active_slots*items_per_slot,
    floor, ceiling). Bad inputs fall back to floor (never below today's depth).

  op = "persona_fires_on_empty"
    INPUT  : {"persona_config": object|null, "queue_empty": bool}
    OUTPUT : {"should_fire": bool}
    Mirrors ``persona_should_fire_on_empty`` composed with
    ``_persona_fires_on_empty_queue_from_config``. True iff the queue is empty
    AND persona_config["fires_on_empty_queue"] is the literal True.

  op = "normalize_tenant_key_requirement"
    INPUT  : {"persona_config": object|null}
    OUTPUT : {"requirement": object|null}
    Mirrors ``normalize_tenant_api_key_requirement``. Returns
    {"tenant_slug": str, "scopes": [str, ...]} or null.

  op = "seed_blocked_on_missing_key"
    INPUT  : {"requirement": object|null, "key_present": bool}
    OUTPUT : {"blocked": bool}
    Mirrors ``seed_blocked_on_missing_tenant_key``. True iff a requirement is
    declared AND key_present is not the literal True.

  ANY op, all branches also return:
    "rationale"   : str
    "self_metric" : {"confidence": float, "decision_path": str}

  Unknown / missing op, or malformed state:
    OUTPUT : {"error": {"reason": str, "op": <whatever was passed>}}
    confidence 0.0 — the spine should treat this as "predicate unavailable" and
    fall through to its existing (interval-gated) behaviour. Fail-safe by
    design: a broken predicate never silently flips a gate on.

The organ is pure:
  - Takes all inputs via JSON; no DB / network calls.
  - Deterministic given the same input.
  - Every defensive guard returns the SAFE direction (the same one the source
    chose) so a broken read never over-promotes, over-fires, or wrongly skips.
"""

from __future__ import annotations

import json
import os
import sys


# ---------------------------------------------------------------------------
# Pure predicate atoms — ported verbatim (semantics-preserving) from
# app/services/persona_seed_predicates.py. The IO wrappers from that module
# are intentionally NOT ported: they belong to the spine.
# ---------------------------------------------------------------------------

def _is_pending_queue_empty(pending_count) -> bool:
    """True iff ``pending_count`` indicates an empty pending queue (== 0).

    Defensive (all → False, the safe direction): None / non-int / bool /
    negative. ``bool`` is rejected explicitly because it subclasses ``int``.
    """
    if pending_count is None:
        return False
    if isinstance(pending_count, bool):
        return False
    if not isinstance(pending_count, int):
        return False
    if pending_count < 0:
        return False
    return pending_count == 0


def _should_promote_backlog(live_depth, target_depth: int = 25) -> bool:
    """True iff a curated-backlog item should be promoted now
    (live_depth < target_depth). Bad inputs → False (never over-promote)."""
    if live_depth is None or isinstance(live_depth, bool) or not isinstance(live_depth, int):
        return False
    if isinstance(target_depth, bool) or not isinstance(target_depth, int):
        return False
    if live_depth < 0 or target_depth < 1:
        return False
    return live_depth < target_depth


def _capacity_target_depth(
    active_slots,
    items_per_slot: int = 3,
    floor: int = 25,
    ceiling: int = 200,
) -> int:
    """clamp(active_slots * items_per_slot, floor, ceiling).

    A bad ``active_slots`` falls back to ``floor`` and a mis-set param is reset
    to its default — the queue never goes below today's behaviour on a broken
    read.
    """
    if isinstance(items_per_slot, bool) or not isinstance(items_per_slot, int) or items_per_slot < 1:
        items_per_slot = 3
    if isinstance(floor, bool) or not isinstance(floor, int) or floor < 1:
        floor = 25
    if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < floor:
        ceiling = max(floor, 200)
    if isinstance(active_slots, bool) or not isinstance(active_slots, int) or active_slots < 0:
        return floor
    return max(floor, min(ceiling, active_slots * items_per_slot))


def _persona_fires_on_empty_queue_from_config(config) -> bool:
    """True iff config["fires_on_empty_queue"] is the literal True.

    Strict identity — truthy non-booleans ("true", 1, "yes") do NOT opt in.
    None / non-dict / key absent → False.
    """
    if config is None:
        return False
    if not isinstance(config, dict):
        return False
    return config.get("fires_on_empty_queue") is True


def _persona_should_fire_on_empty(config, queue_empty) -> bool:
    """True iff the queue is empty (literal True) AND the persona opted in.

    ``config`` is the persona_config dict (the organ receives the config
    directly — the source's ORM-vs-dict tolerance is the spine's concern).
    """
    if queue_empty is not True:
        return False
    return _persona_fires_on_empty_queue_from_config(config)


def _normalize_tenant_api_key_requirement(config):
    """Return {"tenant_slug": str, "scopes": [str, ...]} or None.

    None / not a dict / requirement absent / requirement not a dict /
    tenant_slug missing-or-blank → None.
    """
    if not isinstance(config, dict):
        return None
    req = config.get("requires_tenant_api_key")
    if not isinstance(req, dict):
        return None
    tenant_slug = req.get("tenant_slug")
    if not isinstance(tenant_slug, str) or not tenant_slug.strip():
        return None
    raw_scopes = req.get("scopes")
    scopes = [str(s) for s in raw_scopes] if isinstance(raw_scopes, list) else []
    return {"tenant_slug": tenant_slug.strip(), "scopes": scopes}


def _seed_blocked_on_missing_tenant_key(requirement, key_present) -> bool:
    """True iff a requirement is declared AND key_present is not literal True."""
    if requirement is None:
        return False
    return key_present is not True


# ---------------------------------------------------------------------------
# decide() — discriminated dispatch over state["op"].
# ---------------------------------------------------------------------------

def _ok(output_key, value, rationale, decision_path, confidence=1.0):
    return {
        "output": {output_key: value},
        "rationale": rationale,
        "self_metric": {"confidence": confidence, "decision_path": decision_path},
    }


def _error(reason, op):
    return {
        "output": {"error": {"reason": reason, "op": op}},
        "rationale": f"Predicate unavailable (fail-safe): {reason}",
        "self_metric": {"confidence": 0.0, "decision_path": "error_fallback"},
    }


def decide(state: dict, context: dict | None = None) -> dict:
    """Evaluate one persona-seed predicate. See module docstring for the
    per-op contract. ``context`` is unused; present for orchestrator
    compatibility."""
    context = context or {}

    try:
        if not isinstance(state, dict):
            raise ValueError("state must be an object")

        op = state.get("op")

        if op == "queue_empty":
            pending_count = state.get("pending_count")
            is_empty = _is_pending_queue_empty(pending_count)
            return _ok(
                "is_empty",
                is_empty,
                f"pending_count={pending_count!r} → queue {'empty' if is_empty else 'not empty'}.",
                "queue_empty",
            )

        if op == "promote_backlog":
            live_depth = state.get("live_depth")
            target_depth = state.get("target_depth", 25)
            should = _should_promote_backlog(live_depth, target_depth)
            return _ok(
                "should_promote",
                should,
                f"live_depth={live_depth!r} vs target_depth={target_depth!r} → "
                f"{'promote' if should else 'hold'}.",
                "promote_backlog",
            )

        if op == "capacity_target_depth":
            active_slots = state.get("active_slots")
            items_per_slot = state.get("items_per_slot", 3)
            floor = state.get("floor", 25)
            ceiling = state.get("ceiling", 200)
            depth = _capacity_target_depth(active_slots, items_per_slot, floor, ceiling)
            return _ok(
                "target_depth",
                depth,
                f"active_slots={active_slots!r} × items_per_slot={items_per_slot!r}, "
                f"clamped [{floor!r}, {ceiling!r}] → target_depth={depth}.",
                "capacity_target_depth",
            )

        if op == "persona_fires_on_empty":
            persona_config = state.get("persona_config")
            queue_empty = state.get("queue_empty")
            should = _persona_should_fire_on_empty(persona_config, queue_empty)
            return _ok(
                "should_fire",
                should,
                f"queue_empty={queue_empty!r}, opted_in="
                f"{_persona_fires_on_empty_queue_from_config(persona_config)} → "
                f"{'fire' if should else 'no fire'}.",
                "persona_fires_on_empty",
            )

        if op == "normalize_tenant_key_requirement":
            persona_config = state.get("persona_config")
            requirement = _normalize_tenant_api_key_requirement(persona_config)
            return _ok(
                "requirement",
                requirement,
                "no tenant-API-key requirement declared." if requirement is None
                else f"requirement: tenant_slug={requirement['tenant_slug']!r}, "
                     f"scopes={requirement['scopes']!r}.",
                "normalize_tenant_key_requirement",
            )

        if op == "seed_blocked_on_missing_key":
            requirement = state.get("requirement")
            key_present = state.get("key_present")
            blocked = _seed_blocked_on_missing_tenant_key(requirement, key_present)
            return _ok(
                "blocked",
                blocked,
                f"requirement={'declared' if requirement is not None else 'none'}, "
                f"key_present={key_present!r} → {'block' if blocked else 'seed'}.",
                "seed_blocked_on_missing_key",
            )

        return _error(f"unknown or missing op: {op!r}", op)

    except Exception as e:  # pragma: no cover - defensive
        return _error(str(e), state.get("op") if isinstance(state, dict) else None)


def main() -> int:
    path = os.environ.get("ORGAN_INPUT")
    raw = open(path).read() if path else sys.stdin.read()
    try:
        payload = json.loads(raw)
        state = payload["state"]
    except Exception as e:
        print(json.dumps({"error": f"invalid input: {e}"}), file=sys.stderr)
        return 1
    print(json.dumps(decide(state, payload.get("context")), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
