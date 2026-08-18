# conan-apps

The manifest format that lets a project render as a surface inside
[Conan](https://github.com/thewhatmatters/conan).

An **App** is an ordinary project that declares which of its files may be
read and which may be written. It ships no code to Conan, runs no server, and
imports no SDK. It writes files — as it already does — and adds one manifest
describing them.

```
your-project/
├── .conan/app.json   ← the whole declaration
├── data/…            ← files you already write
└── …
```

Your project does not depend on Conan. It runs on its own, as it always did —
the manifest just says which parts of it are worth showing.

## Quickstart

Create `.conan/app.json` at the root of your project:

```json
{
  "schemaVersion": "1",
  "id": "my-app",
  "name": "My App",
  "icon": "activity",
  "state": {
    "summary": { "kind": "json", "path": "data/summary.json" },
    "notes":   { "kind": "glob", "path": "notes/*.md" }
  }
}
```

That is a complete, valid app. Conan detects it, reads those two entries,
and renders them. Nothing else is required.

To let the surface *do* something, declare an action — a prompt Conan sends to
the agent already running in your project:

```json
"actions": {
  "refresh": {
    "label": "Refresh projections",
    "prompt": "Scrape today's projections and rewrite data/summary.json"
  }
}
```

No daemon, no command handler, no executable code. Your project's own skills and
scripts do the work; the surface re-renders when the files change.

To have the surface get your attention while you are looking somewhere else,
declare an alert file:

```json
"alerts": { "path": "state/alerts.json" }
```

```json
{
  "alerts": [
    { "id": "disk-low", "severity": "warn", "title": "Under 2GB free" }
  ]
}
```

This is the one file a host is allowed to poll while your surface is hidden,
and the only one whose contents the spec defines — a badge has to be countable
without running your code. Keep it small; it is what a human would act on, not
a log. See [`spec/v1.md` §8](spec/v1.md#8-alerts).

## What lives where

| Concern | Owner |
|---|---|
| Data and domain logic | your project |
| Which files are visible, and what they mean | your manifest |
| Layout, colour, type, spacing, theming | the host |

An app declares *what it means*; the host decides what it looks like.
That is what keeps five apps from looking like five different apps.

**In v1 that means layout is not yet yours.** Declarative layout is
[`panels`](spec/v1.md#13-reserved), which is reserved and not in this version, so
a host currently draws each app's surface with code it ships itself, bound to
your `id`. A manifest today declares discovery, readable state, writable gates
and alerts — not the arrangement of a panel. See §13 for the open question
holding `panels` back.

## Repository map

| Path | Contents |
|---|---|
| [`spec/v1.md`](spec/v1.md) | The normative specification |
| [`spec/app.schema.json`](spec/app.schema.json) | JSON Schema for `app.json` |
| [`spec/alerts.schema.json`](spec/alerts.schema.json) | JSON Schema for the alert file (§8) |
| [`examples/`](examples/) | Real manifests from three different projects |
| [`validator/check.py`](validator/check.py) | Conformance check for a project — containment, cross-references, schema |

```
python validator/check.py /path/to/your-project
```

It delegates schema conformance to the schemas themselves and adds what they
cannot express: the four detection states of §3 kept distinguishable, symlink-aware
containment down to the members of a `dir` or `glob`, whether an alert names a
gate that exists, and whether a declared path is the kind of thing it claims to be.

| Exit | Meaning |
|---|---|
| `0` | Conforming |
| `1` | Findings — `invalid`, `unsupported-version`, or errors in a valid manifest |
| `2` | `UNKNOWN` — the check could not run (no node/network for `npx ajv-cli`) |

Exit `2` exists so a missing toolchain can never read as a pass. The validator
does not report `PASS` on a manifest it did not actually validate.

## Examples

| Example | Shape it demonstrates |
|---|---|
| [`robinhood-bot`](examples/robinhood-bot/.conan/app.json) | Many JSON state files, dated markdown globs, a flag-file gate |
| [`sagan`](examples/sagan/.conan/app.json) | An append-only JSONL event log that is both state and gate |
| [`dfs-optimizer`](examples/dfs-optimizer/.conan/app.json) | Agent-invoked actions and a generated-output directory |

The `sagan` example is written *about* Sagan, not *by* it — it exists to prove
the schema describes a second, independently designed project without
special-casing. Sagan itself is unchanged.

## Status

**v1 — draft.** One host (Conan). The format is versioned from the first
commit, and hosts refuse `schemaVersion` values they do not know, so a v2
can add fields without breaking anything written against v1.
