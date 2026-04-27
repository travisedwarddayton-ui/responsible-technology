# Virtual Marker™ Ontology — Source of Truth

Per **ADR-013**, all `:Concept`, `:Rule`, `:ReasonCode`, and
`:Jurisdiction` nodes in FalkorDB are authored as YAML files in this
directory. CI applies the YAML to FalkorDB on merge to `main`.

## Layout

```
ontology/
├── concepts/         # 11 :Concept nodes (Person, CreditFacility, ...)
├── features/         # :Feature subtypes (derived signals — ~40 in v1)
├── rules/            # :Rule nodes (36 in v1)
├── rules/v2/         # post-pilot rule expansion (empty in v1)
├── reason-codes/     # :ReasonCode nodes (~25 in v1)
├── jurisdictions/    # :Jurisdiction nodes (1 in v1: US-NJ)
└── references/       # :Reference nodes (regulatory + research citations)
```

## Authoring

1. Branch from `main`
2. Add or modify a YAML file under the relevant subdirectory
3. Open a PR — CI runs:
   - yamllint + schema-validate
   - DSL compile (CEL parse + feature-existence check)
   - Embedding refresh
   - Recall smoke test (the rule must be retrievable by its intended query)
   - Backtest report (for rule changes only)
4. On merge: cypher-runner upserts to FalkorDB; rule enters `shadow` status

## File format

Files may contain either a single node or a bundle. CI flattens bundles
into per-node `:Rule` upserts. The v1 library ships as bundles
(`_v1_*.yaml`) for review convenience; subsequent additions should use
per-rule files unless they are part of a coherent thematic batch.

- **Single rule** — `R{NNN}_<snake_name>.yaml` with top-level keys
- **Bundle** — `_<group_name>.yaml` with `defaults:` + `rules:` (or
  `reason_codes:`, `references:`) array. `defaults:` are deep-merged
  into each entry.

## Naming conventions

- **Rules** — `R{NNN}_<snake_name>.yaml` (e.g. `R020_deposit_calendar_density_high.yaml`)
- **Reason codes** — `<SCREAMING_SNAKE>.yaml`
- **Concepts** — `<PascalCase>.yaml`
- **References** — `<source>_<year>.yaml` (e.g. `playtech_moh_2021.yaml`)
- **Bundles** — `_<theme>.yaml` (leading underscore signals "expand-on-load")

## See also

- `docs/rules-engine-architecture.md` — full design
- `docs/ontology-creation-process.md` — workflow + lifecycle
- `docs/decisions.md` — ADR-013, ADR-014
