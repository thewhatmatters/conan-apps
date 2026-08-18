#!/usr/bin/env python3
"""Check a project against the Conan App Manifest spec.

  python validator/check.py /path/to/project

Schema conformance is delegated to ajv (via npx) because the schemas are the
normative artifact and re-implementing them here would create a second, drifting
definition. What this script adds is everything a JSON Schema CANNOT express:

  - the four detection states of §3, kept distinguishable
  - containment after symlink resolution (§9), which is the security rule
  - cross-references between blocks — an alert naming a gate that exists (§8.2)
  - whether declared paths actually resolve to the kind of thing they claim
  - unrecognised keys, as warnings — the schemas permit them by design (§4),
    so this is the only place a typo gets caught

Exit codes:
  0  conforming
  1  findings — invalid, unsupported-version, or errors in a valid manifest
  2  the check could not be completed (see UNKNOWN below)

A check that cannot fail is worse than no check. If schema validation cannot
run — no node, no network, npx unavailable — this reports UNKNOWN and exits 2.
It never reports PASS on a manifest it did not actually validate.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SPEC = Path(__file__).resolve().parent.parent / "spec"
SUPPORTED_VERSION = "1"

MANIFEST_KEYS = {
    "schemaVersion", "id", "name", "description", "icon",
    "state", "gates", "actions", "alerts",
}
ENTRY_KEYS = {"state": {"kind", "path"}, "gates": {"kind", "path"}}
ACTION_KEYS = {"label", "prompt"}
ALERT_KEYS = {"path"}

errors: list[str] = []
warnings: list[str] = []
notes: list[str] = []
schema_unchecked = False


def ajv(schema: Path, doc: Path) -> list[str] | None:
    """Validate `doc` against `schema`.

    Returns [] when the document conforms, a list of human-readable reasons when
    it does not, and None when the check could not be run at all. The caller
    MUST distinguish the last case from success — conflating them is how an
    invalid manifest passes on a box without node.
    """
    global schema_unchecked
    try:
        r = subprocess.run(
            ["npx", "--yes", "ajv-cli@5", "validate", "-s", str(schema),
             "--spec=draft2020", "--errors=json", "--all-errors", "-d", str(doc)],
            capture_output=True, text=True, timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        schema_unchecked = True
        errors.append(
            f"schema validation could not run ({e}) — this manifest has NOT been "
            f"checked against {schema.name}")
        return None
    if r.returncode == 0:
        return []
    return _explain(f"{r.stdout}\n{r.stderr}")


def _explain(output: str) -> list[str]:
    """Turn ajv's report into reasons. Its last line is `]`, which explains nothing."""
    start = output.find("[")
    if start != -1:
        try:
            return [
                f"{e.get('instancePath') or '(root)'} {e.get('message', '')}".strip()
                for e in json.loads(output[start:output.rfind("]") + 1])
            ] or ["schema validation failed with no reported reason"]
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass
    lines = [ln.strip() for ln in output.splitlines() if ln.strip() not in ("", "[", "]")]
    return lines or ["schema validation failed with no reported reason"]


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


def unknown_keys(m: dict) -> None:
    """The schemas permit unrecognised keys (§4). Nobody else would catch a typo."""
    for key in sorted(set(m) - MANIFEST_KEYS):
        warnings.append(f"unrecognised manifest key '{key}' — ignored by hosts (§4)")
    for block, allowed in ENTRY_KEYS.items():
        for name, entry in (m.get(block) or {}).items():
            if isinstance(entry, dict):
                for key in sorted(set(entry) - allowed):
                    warnings.append(f"unrecognised key '{key}' in {block}.{name} (§4)")
    for name, entry in (m.get("actions") or {}).items():
        if isinstance(entry, dict):
            for key in sorted(set(entry) - ACTION_KEYS):
                warnings.append(f"unrecognised key '{key}' in actions.{name} (§4)")
    if isinstance(m.get("alerts"), dict):
        for key in sorted(set(m["alerts"]) - ALERT_KEYS):
            warnings.append(f"unrecognised key '{key}' in alerts (§4)")


def check_paths(root: Path, m: dict) -> None:
    """§9 containment, and §5 agreement between a declared kind and what is there."""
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

            # §9 applies to what is actually read, not only to what is declared.
            # A dir or glob is a container; its members are the files a host opens,
            # and a symlink inside one escapes a check that only sees the container.
            if kind == "dir" and target.is_dir():
                members = sorted(target.iterdir())
            elif kind == "glob" and target.parent.is_dir():
                members = sorted(target.parent.glob(target.name))
            else:
                members = []
            for member in members:
                if contained(root, str(member.relative_to(root.resolve()))) is None:
                    errors.append(
                        f"{block}.{name}: member '{member.name}' resolves outside "
                        f"the app root (§9)")


def check_alerts(root: Path, m: dict) -> None:
    alerts = m.get("alerts")
    if not alerts:
        notes.append("no alerts declared — the surface cannot badge while hidden (§8)")
        return
    target = contained(root, alerts.get("path", ""))
    if target is None:
        errors.append(f"alerts: '{alerts.get('path')}' escapes the app root (§9)")
        return
    if not target.exists():
        warnings.append(f"alerts: '{alerts['path']}' does not exist yet")
        return
    reasons = ajv(SPEC / "alerts.schema.json", target)
    if reasons is None:
        return
    if reasons:
        for reason in reasons:
            errors.append(f"alert file fails alerts.schema.json: {reason}")
        return
    doc = json.loads(target.read_text())
    declared_gates = set((m.get("gates") or {}).keys())
    seen: set[str] = set()
    for a in doc.get("alerts") or []:
        aid = a.get("id")
        gate = a.get("gate")
        if gate and gate not in declared_gates:
            errors.append(
                f"alert '{aid}' names gate '{gate}', which is not in this manifest (§8.2)")
        if aid is None:
            errors.append("an alert has no 'id'; hosts dedupe on it and will re-notify (§8.3)")
        elif aid in seen:
            errors.append(f"duplicate alert id '{aid}' (§8.3)")
        else:
            seen.add(aid)
    print(f"alerts:    {len(doc.get('alerts') or [])} active")


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    manifest_path = root / ".conan" / "app.json"

    print(f"app root: {root}")

    # --- §3 detection: four states, and they stay distinguishable --------------
    if not manifest_path.exists():
        print("detected:  absent — no .conan/app.json, not an app")
        return 1

    try:
        m = json.loads(manifest_path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        print("detected:  invalid")
        errors.append(f"manifest is not valid JSON: {e}")
        return report()

    if not isinstance(m, dict):
        print("detected:  invalid")
        errors.append("manifest is not a JSON object")
        return report()

    # Version is read BEFORE schema validation. app.schema.json pins
    # schemaVersion to "1", so validating a v2 manifest against it would report
    # a generic schema failure — collapsing two of the four states §3 requires
    # be told apart. One is fixable by the author; the other by upgrading Conan.
    declared = m.get("schemaVersion")
    if isinstance(declared, str) and declared != SUPPORTED_VERSION:
        print(f"detected:  unsupported-version — manifest declares "
              f"schemaVersion {declared!r}, this validator implements "
              f"{SUPPORTED_VERSION!r}")
        print("           The manifest may be perfectly well-formed. A host must "
              "say so rather than call it malformed (§3, §12).")
        return 1

    reasons = ajv(SPEC / "app.schema.json", manifest_path)
    if reasons is None:
        print("detected:  unknown — schema validation could not run")
        return report()
    if reasons:
        print("detected:  invalid")
        for reason in reasons:
            errors.append(f"manifest fails app.schema.json: {reason}")
        return report()

    print("detected:  valid")
    print(f"manifest:  {m.get('id')} — {m.get('name')} (schemaVersion {m.get('schemaVersion')})")

    unknown_keys(m)
    check_paths(root, m)
    check_alerts(root, m)

    notes.append("atomic writes (§10.3) cannot be checked statically — verify in the app's writers")
    return report()


def report() -> int:
    for label, items in (("ERROR", errors), ("WARN", warnings), ("NOTE", notes)):
        for item in items:
            print(f"  [{label:5}] {item}")
    if schema_unchecked:
        print(f"\nUNKNOWN — could not validate; {len(errors)} error(s), "
              f"{len(warnings)} warning(s)")
        return 2
    verdict = "FAIL" if errors else "PASS"
    print(f"\n{verdict} — {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
