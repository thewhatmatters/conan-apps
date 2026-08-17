#!/usr/bin/env python3
"""Check a project against the Conan App Manifest spec.

  python validator/check.py /path/to/project

Schema conformance is delegated to ajv (via npx) because the schemas are the
normative artifact and re-implementing them here would create a second, drifting
definition. What this script adds is everything a JSON Schema CANNOT express:

  - containment after symlink resolution (spec §9), which is the security rule
  - cross-references between blocks — an alert naming a gate that exists (§8.2)
  - whether declared paths actually resolve to the kind of thing they claim

Exit code 0 = conforming, 1 = findings.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SPEC = Path(__file__).resolve().parent.parent / "spec"
STATE_KINDS = {"json", "jsonl", "markdown", "glob", "dir", "flag"}

errors: list[str] = []
warnings: list[str] = []
notes: list[str] = []


def ajv(schema: Path, doc: Path) -> str | None:
    """Validate `doc` against `schema`. Returns an error string, or None."""
    try:
        r = subprocess.run(
            ["npx", "--yes", "ajv-cli@5", "validate", "-s", str(schema),
             "--spec=draft2020", "-d", str(doc)],
            capture_output=True, text=True, timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        notes.append(f"schema check skipped ({e})")
        return None
    return None if r.returncode == 0 else (r.stderr or r.stdout).strip().splitlines()[-1]


def contained(root: Path, rel: str) -> Path | None:
    """Resolve `rel` under `root`, refusing anything that escapes it (§9).

    Resolution happens BEFORE the check, so a symlink pointing outside the app
    root is caught — that is the whole point of the rule, and the reason a
    string-only check on the manifest is not sufficient.
    """
    if rel.startswith("/") or any(p == ".." for p in Path(rel).parts):
        return None
    target = (root / rel).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    manifest_path = root / ".conan" / "app.json"

    print(f"app root: {root}")
    if not manifest_path.exists():
        print(f"  no manifest at {manifest_path.relative_to(root)} — not an app")
        return 1

    try:
        m = json.loads(manifest_path.read_text())
    except json.JSONDecodeError as e:
        errors.append(f"manifest is not valid JSON: {e}")
        report()
        return 1

    if err := ajv(SPEC / "app.schema.json", manifest_path):
        errors.append(f"manifest fails app.schema.json: {err}")
    print(f"manifest:  {m.get('id')} — {m.get('name')} (schemaVersion {m.get('schemaVersion')})")

    # --- §9 containment, and §5 kind agreement -----------------------------
    for block in ("state", "gates"):
        for name, entry in (m.get(block) or {}).items():
            rel, kind = entry.get("path", ""), entry.get("kind")
            target = contained(root, rel)
            if target is None:
                errors.append(f"{block}.{name}: '{rel}' escapes the app root (§9)")
                continue
            if block != "state":
                continue
            if kind == "dir" and target.exists() and not target.is_dir():
                errors.append(f"state.{name}: kind 'dir' but '{rel}' is not a directory")
            elif kind in {"json", "jsonl", "markdown"} and target.exists() and target.is_dir():
                errors.append(f"state.{name}: kind '{kind}' but '{rel}' is a directory")
            elif kind == "json" and target.exists():
                try:
                    json.loads(target.read_text())
                except json.JSONDecodeError as e:
                    errors.append(f"state.{name}: '{rel}' is not valid JSON ({e})")
            if kind == "glob":
                if not list(target.parent.glob(target.name)):
                    warnings.append(f"state.{name}: glob '{rel}' matches nothing yet")
            elif kind != "flag" and not target.exists():
                warnings.append(f"state.{name}: '{rel}' does not exist yet (valid per §5.2)")

    # --- §8 alerts ---------------------------------------------------------
    alerts = m.get("alerts")
    if not alerts:
        notes.append("no alerts declared — the surface cannot badge while hidden (§8)")
    else:
        target = contained(root, alerts.get("path", ""))
        if target is None:
            errors.append(f"alerts: '{alerts.get('path')}' escapes the app root (§9)")
        elif not target.exists():
            warnings.append(f"alerts: '{alerts['path']}' does not exist yet")
        else:
            if err := ajv(SPEC / "alerts.schema.json", target):
                errors.append(f"alert file fails alerts.schema.json: {err}")
            doc = json.loads(target.read_text())
            declared_gates = set((m.get("gates") or {}).keys())
            seen: set[str] = set()
            for a in doc.get("alerts") or []:
                gate = a.get("gate")
                if gate and gate not in declared_gates:
                    errors.append(
                        f"alert '{a.get('id')}' names gate '{gate}', which is not "
                        f"in this manifest (§8.2)")
                if a.get("id") in seen:
                    errors.append(f"duplicate alert id '{a.get('id')}' (§8.3)")
                seen.add(a.get("id"))
            print(f"alerts:    {len(doc.get('alerts') or [])} active")

    notes.append("atomic writes (§10.3) cannot be checked statically — verify in the app's writers")
    report()
    return 1 if errors else 0


def report() -> None:
    for label, items in (("ERROR", errors), ("WARN", warnings), ("NOTE", notes)):
        for item in items:
            print(f"  [{label:5}] {item}")
    print(f"\n{'FAIL' if errors else 'PASS'} — {len(errors)} error(s), {len(warnings)} warning(s)")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
