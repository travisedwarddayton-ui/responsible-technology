---
spec_id: P1-10
gap_section: "OC-2 follow-through: generate Python + JS SDKs from OpenAPI"
priority: P1
item_type: code_proposal
affected_files:
  - .github/workflows/sdk-publish.yml   # NEW
  - scripts/generate_sdks.sh            # NEW
  - sdks/python/                        # NEW dir (generated)
  - sdks/typescript/                    # NEW dir (generated)
  - pyproject.toml                      # OPTIONAL: dev dep for openapi-generator
affected_tests:
  - tests/test_sdk_python_import.py     # NEW
blocked_by: []
---

# P1-10 — Generate Python + TypeScript SDKs from OpenAPI spec

## Problem

The WagerTrust site claims "RESTful APIs and SDKs in 6 languages." Zero
SDKs exist in the repo; only the FastAPI auto-generated OpenAPI spec
does. P0-3 (marketing copy fix) gives marketing room to either drop
the claim or generate at least one SDK. This spec is the engineering
side of "generate the SDK" — Python + TypeScript, the two highest-
leverage languages for our customer base.

## Approach

Use `openapi-generator-cli` (Java-based, well-maintained, widely used).
The OpenAPI spec is served at `GET /openapi.json` when the service is
up. CI:
1. Spin up the service container.
2. Fetch `/openapi.json`.
3. Run openapi-generator with python + typescript-axios templates.
4. Run a smoke test on the generated Python SDK (`import` + a noop
   call against a mocked client).
5. On main branch, publish to PyPI + npm with semver from the OpenAPI
   info.version.

## Change-list

### Edit 1 — `scripts/generate_sdks.sh`

Shell script: docker-pull openapi-generator, run twice (python + ts-axios),
emit into `sdks/python/` and `sdks/typescript/`. Idempotent.

### Edit 2 — `.github/workflows/sdk-publish.yml`

GitHub Actions workflow:
- on push to main + tag matching `v*` → run generate_sdks.sh.
- Run pytest on tests/test_sdk_python_import.py.
- On tag: publish to PyPI (PYPI_TOKEN secret) + npm (NPM_TOKEN secret).

### Edit 3 — package metadata

Python SDK: `wagertrust-sdk` (PyPI name).
TypeScript SDK: `@wagertrust/sdk` (npm scope).
Both pinned to the OpenAPI info.version (currently 0.1.0 per api.py:43).

### Edit 4 — `tests/test_sdk_python_import.py`

Verifies the generated SDK is importable + has the 5 expected endpoint
methods (authorise, settle, cancel, balance, revoke).

## Acceptance criteria

1. `scripts/generate_sdks.sh` produces `sdks/python/` and
   `sdks/typescript/` from the live `/openapi.json`.
2. `pip install -e sdks/python/` succeeds.
3. `npm install ./sdks/typescript/` succeeds.
4. `tests/test_sdk_python_import.py` passes.
5. CI workflow runs on push to main and produces release artifacts on tag.

## Invariants

- I1. The OpenAPI spec at `/openapi.json` is the single source of truth.
  Hand-edits to generated SDK code are forbidden (CI overwrites them).
- I2. SDK semver tracks OpenAPI info.version; breaking changes in api.py
  require a major bump.

## New tests

`tests/test_sdk_python_import.py` — host-side; mocks the HTTP client
via `responses` library.

## Rollback

Delete `sdks/`, `scripts/generate_sdks.sh`, and the CI workflow file.
Marketing copy reverts to "OpenAPI generate-your-own."

## Risks

- **R1.** openapi-generator is Java-based; CI runtime is heavier.
  Acceptable tradeoff for unmaintained-by-hand SDK.
- **R2.** Generated SDK quality varies by language. Python + TypeScript
  templates are mature; other languages may need post-generation tweaks
  (excluded from this PR).
- **R3.** First-time publish to PyPI/npm requires manual reservation
  of the package name + token setup. Counted as setup work, not code.
