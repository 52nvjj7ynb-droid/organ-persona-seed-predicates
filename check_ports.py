#!/usr/bin/env python3
"""Connection-standard port checker for organ-persona-seed-predicates.

Asserts the four invariants the connection standard requires of a published
port map, ADAPTED for a multi-operation organ (decide() dispatches on an 'op'
discriminator, so different branches read different inputs and write different
outputs):

  1. ports.json parses and has the {"inputs":[{name,type,required}],
     "outputs":[{name,type}]} shape.
  2. Every declared type exists in the orchestrator type vocabulary (types.json).
  3. INPUTS — the set of names declared as inputs EXACTLY equals the set of
     string-literal keys passed to ``state.get(...)`` anywhere in organ.py.
     (Union across all op branches: no declared input is unread, no read state
     key is undeclared.)
  4. OUTPUTS (union-coverage, because each op writes a different subset) —
     running decide() over the committed samples (which collectively exercise
     every op + the error path):
       (a) every key written under the result "output" dict is a DECLARED
           output (no undeclared output escapes), AND
       (b) every DECLARED output is produced by at least one sample (no dead
           declaration).

Exit non-zero (fail the conformance Action) on any violation. Negative-tested
in test_organ.py.
"""

from __future__ import annotations

import ast
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _fail(msg: str) -> None:
    print(f"check_ports: FAIL — {msg}", file=sys.stderr)
    sys.exit(1)


def _load_vocabulary() -> set:
    with open(os.path.join(HERE, "types.json")) as f:
        types_doc = json.load(f)
    vocab = types_doc.get("types")
    if not isinstance(vocab, dict) or not vocab:
        _fail("types.json has no non-empty 'types' object")
    return set(vocab.keys())


def _load_ports() -> dict:
    with open(os.path.join(HERE, "ports.json")) as f:
        return json.load(f)


def _validate_shape(ports: dict, vocab: set):
    if not isinstance(ports, dict):
        _fail("ports.json is not an object")
    for section, required_keys in (("inputs", {"name", "type", "required"}),
                                   ("outputs", {"name", "type"})):
        entries = ports.get(section)
        if not isinstance(entries, list) or not entries:
            _fail(f"ports.json '{section}' must be a non-empty list")
        for e in entries:
            if not isinstance(e, dict):
                _fail(f"{section} entry is not an object: {e!r}")
            missing = required_keys - set(e.keys())
            if missing:
                _fail(f"{section} entry {e!r} missing keys {sorted(missing)}")
            if e["type"] not in vocab:
                _fail(f"{section} '{e['name']}' has type '{e['type']}' "
                      f"not in vocabulary {sorted(vocab)}")
            if section == "inputs" and not isinstance(e["required"], bool):
                _fail(f"input '{e['name']}' has non-boolean 'required'")


def _state_get_keys_in_organ() -> set:
    """Collect every string-literal key passed to ``state.get(...)`` in organ.py."""
    with open(os.path.join(HERE, "organ.py")) as f:
        tree = ast.parse(f.read())
    keys = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "state"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            keys.add(node.args[0].value)
    return keys


def _check_inputs(ports: dict):
    declared = {e["name"] for e in ports["inputs"]}
    read = _state_get_keys_in_organ()
    undeclared = read - declared
    if undeclared:
        _fail(f"organ reads state keys not declared as inputs: {sorted(undeclared)}")
    unread = declared - read
    if unread:
        _fail(f"declared inputs never read via state.get(): {sorted(unread)}")


def _check_outputs(ports: dict):
    sys.path.insert(0, HERE)
    import organ  # noqa: E402

    declared = {e["name"] for e in ports["outputs"]}
    sample_dir = os.path.join(HERE, "samples")
    if not os.path.isdir(sample_dir):
        _fail("samples/ directory is required for output union-coverage")

    produced = set()
    for fn in sorted(os.listdir(sample_dir)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(sample_dir, fn)) as f:
            payload = json.load(f)
        result = organ.decide(payload["state"], payload.get("context"))
        out = result.get("output")
        if not isinstance(out, dict) or not out:
            _fail(f"sample {fn}: decide() output is not a non-empty object")
        produced |= set(out.keys())

    undeclared = produced - declared
    if undeclared:
        _fail(f"decide() writes output keys not declared: {sorted(undeclared)}")
    unproduced = declared - produced
    if unproduced:
        _fail("declared outputs never produced by any sample "
              f"(add a covering sample): {sorted(unproduced)}")


def main() -> int:
    vocab = _load_vocabulary()
    ports = _load_ports()
    _validate_shape(ports, vocab)
    _check_inputs(ports)
    _check_outputs(ports)
    print("check_ports: OK — ports.json valid, types in vocabulary, "
          "inputs match state.get() keys, outputs covered by samples.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
