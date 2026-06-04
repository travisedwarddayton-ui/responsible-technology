---
spec_id: P0-6
gap_section: "Patent §1.2: Claims 2-10 unknown"
priority: P0
item_type: code_proposal   # WebFetch + doc extend; no schema/code change
affected_files:
  - docs/us-12573261-b2.md
  - docs/gap-analysis.md   # update §1.2 with retrieved claim coverage
affected_tests: []
blocked_by: []
---

# P0-6 — Retrieve Claims 2-10 and extend the patent validation

## Problem

The USPTO Official Gazette page for US 12,573,261 B2 only publishes Claim 1. Claims 2-10 (likely dependent claims narrowing Claim 1, possibly an additional independent system claim) are in the full grant. Without them:

- Dependent-claim coverage is unknown.
- A dependent claim could narrow the waterfall (good — fewer steps to practice) or widen it (bad — more practice debt).
- We can't tell whether step-(d)-(g) gaps are mitigated by any dependent claim's alternative language.

## Source candidates (in priority order)

1. **Google Patents** — `https://patents.google.com/patent/US12573261B2/en` — usually has full claims as inline text; easiest to scrape.
2. **USPTO PPUBS** — `https://ppubs.uspto.gov/pubwebapp/external.html?q=12573261.pn.&db=USPAT` — authoritative but JS-heavy; may not curl cleanly. Fallback: PPUBS PDF download.
3. **WIPO PATENTSCOPE** — `https://patentscope.wipo.int/search/en/detail.jsf?docId=WO2021243286` — has the PCT publication which may carry equivalent claim numbering.

The graph's `qwen_proposal_node` for this item is really a WebFetch + parse + append job. Output is markdown appended to `docs/us-12573261-b2.md`.

## Change-list (file:line)

### Edit 1 — fetch claims 2-10

WebFetch the highest-priority source; if its content is paywalled, JS-rendered, or otherwise non-parseable, fall through to the next source. Acceptance: claims 2-10 captured verbatim.

Failure mode: if all three sources fail, the graph emits a `human_review` task with a note to obtain the patent PDF manually (e.g., USPTO order, $3) and rerun.

### Edit 2 — extend `docs/us-12573261-b2.md`

Append a `## Claim N (verbatim)` section per claim. Each section preserves:

- Independent-vs-dependent label.
- Parent claim reference for dependents (e.g., "The method of claim 1, wherein ...").
- All clause structure (a, b, c subdivisions) intact.

Remove the existing "Claims 2-10 NOT IN GAZETTE" section once they're added.

### Edit 3 — extend `docs/gap-analysis.md` §1

For each retrieved claim, add a step-by-step validation row to §1.1 or a new §1.4 sub-section (depending on whether it's a dependent of Claim 1 or independent).

For each step:
- Trace to implementation surface (similar to the Claim 1 walk).
- Mark ✅ / 🟡 / ❌.
- Cite file:line evidence.

Update the executive-summary count in `docs/gap-analysis.md` to reflect added items.

### Edit 4 — re-classify P0-1 if a dependent claim mitigates the gap

If a dependent claim explicitly carves out the cash-then-credit waterfall as optional (e.g., "the method of claim 1, wherein steps (d)-(g) are performed only when..."), reclassify P0-1's severity in the gap analysis. Do NOT cancel P0-1 — practicing the independent claim still matters — but note the relationship.

## Acceptance criteria

1. `docs/us-12573261-b2.md` contains verbatim text for all 10 claims.
2. Each claim is labeled independent or dependent (with parent reference).
3. `docs/gap-analysis.md` §1 enumerates a coverage decision per claim.
4. Top-line counts in the gap-analysis executive summary are updated to include claim 2-10 items.
5. If any dependent claim's coverage is ❌ MISSING with higher severity than Claim 1's (d-g) gaps, it is added to the P0 roadmap; otherwise, it goes to P1 or P2 by severity.

## Invariants

- I1. **Verbatim transcription.** Claim text is not paraphrased. If WebFetch's quote-cap blocks verbatim, fall back to Bash + curl + Read (same approach used for retrieving Claim 1).
- I2. The gazette extract (Claim 1 section in `docs/us-12573261-b2.md`) is NOT edited — only appended-to.
- I3. Source URLs and retrieval dates are recorded for every appended claim.

## New tests

None — this is a documentation + analysis task, not code.

## Rollback

`git revert` — single commit.

## Risks

- **R1.** WebFetch 125-char quote cap could prevent verbatim transcription. Mitigation: use `curl` + Read tool, the same way Claim 1 was retrieved (`/tmp/us12573261.html` workflow).
- **R2.** Google Patents and PPUBS occasionally serve JS-rendered claim text that isn't in the static HTML. Mitigation: try multiple sources; if all fail, escalate to human review with a PDF order recommendation.
- **R3.** Dependent claims may cite unincorporated material (other patents, RFCs, IEEE specs). The analysis only validates against this codebase; external citations are noted but not chased.
