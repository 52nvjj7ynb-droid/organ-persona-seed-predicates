# organ-persona-seed-predicates

A pure, multi-operation **decider** for the persona-seed empty-queue fast path
(Stream 33). Extracted from `discovery-engine`'s
`app/services/persona_seed_predicates.py`, which the platform's seed gate
(`persona_service.find_local_cron_personas_due_for_seed`) consults before
falling through to the interval gate.

The source module interleaves two concerns:

1. **PURE DECIDE** — typed predicate atoms: `inputs → declared, checkable output`.
2. **IO WRAPPERS** — `_count_pending_local_cron_work_items`,
   `_count_active_worker_slots`, `_tenant_api_key_present` query the DB.

This organ is the **pure DECIDE half**. The spine performs the counts / key
lookups and hands the resulting scalars in via `state`. The organ never touches
the DB or the network and is deterministic given the same input.

## Contract

`decide(state, context) -> {"output": {...}, "rationale": str, "self_metric": {...}}`

Dispatch is on the required `state["op"]` discriminator. Each call produces
exactly **one** of the declared outputs:

| `op` | inputs | output | source atom |
|------|--------|--------|-------------|
| `queue_empty` | `pending_count: int` | `is_empty: bool` | `is_pending_queue_empty` |
| `promote_backlog` | `live_depth: int`, `target_depth: int=25` | `should_promote: bool` | `should_promote_backlog` |
| `capacity_target_depth` | `active_slots: int`, `items_per_slot: int=3`, `floor: int=25`, `ceiling: int=200` | `target_depth: int` | `capacity_target_depth` |
| `persona_fires_on_empty` | `persona_config: obj\|null`, `queue_empty: bool` | `should_fire: bool` | `persona_should_fire_on_empty` |
| `normalize_tenant_key_requirement` | `persona_config: obj\|null` | `requirement: obj\|null` | `normalize_tenant_api_key_requirement` |
| `seed_blocked_on_missing_key` | `requirement: obj\|null`, `key_present: bool` | `blocked: bool` | `seed_blocked_on_missing_tenant_key` |
| _unknown / missing / malformed_ | — | `error: obj` (confidence 0.0) | fail-safe |

Every defensive guard returns the **safe direction** the source chose — a broken
read never over-promotes, over-fires, or wrongly skips a persona. Strict-identity
checks (only the literal `True` clears `queue_empty` / the opt-in flag / `key_present`)
are preserved so a truthy `"true"` string can't accidentally flip a gate.

## Run

```bash
ORGAN_INPUT=samples/01_queue_empty.json python3 organ.py   # or pipe JSON on stdin
python3 check_ports.py                                     # connection-standard port check
python3 -m pytest -v                                       # 73 tests
```

## Connection standard (`ports.json`)

`ports.json` is the connection-standard port map — `inputs` (with `required`)
and `outputs`, each typed against the orchestrator vocabulary. `check_ports.py`
(wired into the conformance Action) asserts:

1. `ports.json` parses and has the right shape.
2. Every declared type exists in the type vocabulary (`types.json`).
3. **Inputs** — declared input names exactly equal the set of `state.get(...)`
   keys read by `decide()` (union across all op branches).
4. **Outputs** (union-coverage) — every key `decide()` writes under `output`
   over the committed samples is declared, and every declared output is produced
   by at least one sample.

### ⚠️ Vendored `types.json` — reconcile with the orchestrator

At build time the canonical connection standard
(`Data-Flow-Advisory/orchestrator` @ `feat/drift-gate`: `CONNECTORS.md` +
`types.json`) was **unreachable (HTTP 404)**. To keep the conformance check
self-contained and green, this organ **vendors** the JSON-primitive vocabulary
locally in `types.json` (`string`, `integer`, `number`, `boolean`, `object`,
`array`). All ports map to those primitives — **no new type was needed**.

When the orchestrator repo becomes readable, reconcile these type names against
the canonical `types.json` and drop the vendored copy in favour of a reference.

> **Note on provenance.** This organ did not previously exist in the org. It was
> **built** from the clean, pure source `persona_seed_predicates.py` using the
> sibling `organ-persona-seed-dedupe` as the structural template, then shipped
> with this port map. Published to a user namespace because the bot lacks org
> `CreateRepository` permission — **transfer to `Data-Flow-Advisory` to adopt**.
