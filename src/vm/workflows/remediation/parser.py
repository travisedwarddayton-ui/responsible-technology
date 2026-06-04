"""Parse docs/gap-analysis.md + docs/remediation/specs/*.md into WorkItems.

Two stages:

  load_gap_analysis_index  — reads §6 roadmap table; produces the (spec_id,
                             gap_section, priority) tuples that drive the
                             rest. SHA-256 of the file is the idempotency
                             key for re-runs.

  load_engineering_spec    — for each spec_id, reads docs/remediation/specs/
                             <spec_id>-*.md; parses the YAML frontmatter
                             and the markdown body; hydrates the WorkItem.

This module replaces the design's draft_engineering_spec node — per the
project's no_api_self_calls rule, specs are INPUT to the graph and the
architect work happens out-of-band.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import yaml

from vm.workflows.remediation.state import WorkItem


# ─────────────────────────────────────────────────────────────────────
# Gap analysis roadmap table parser
# ─────────────────────────────────────────────────────────────────────

# Matches §6 roadmap table rows. The table has 4 columns: # | Item | Source | Effort
# We extract the row number, the human-readable item description, and the
# Source column which carries the gap_section reference.
_ROADMAP_ROW_RE = re.compile(
    r"^\|\s*(\d+)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*$",
    re.MULTILINE,
)

# Maps roadmap-row index to (priority, spec_id, item_type).
# This is the only place priority↔roadmap-row mapping lives.
# Items #1-6 are P0; #7-12 are P1; #13-17 are P2.
_ROADMAP_HEADERS = {
    "p0": (1, 6),
    "p1": (7, 12),
    "p2": (13, 17),
}


def _priority_for_row(row_no: int) -> str | None:
    for prio, (lo, hi) in _ROADMAP_HEADERS.items():
        if lo <= row_no <= hi:
            return prio.upper()
    return None


def load_gap_analysis_index(gap_analysis_path: str) -> list[dict[str, Any]]:
    """Read docs/gap-analysis.md; return a list of roadmap rows.

    Each row is a dict {row_no, priority, item_text, source_text, effort}.
    The (row_no, priority) tuple is used to derive the spec_id slot
    (P0-1 .. P0-6 .. P1-7 .. etc.).
    """
    text = Path(gap_analysis_path).read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    # Skip the header row + separator (`| # | Item | Source | Effort |`).
    for m in _ROADMAP_ROW_RE.finditer(text):
        cell1, cell2, cell3, cell4 = m.group(1), m.group(2), m.group(3), m.group(4)
        # Only accept rows where cell1 is a numeric roadmap index.
        if not cell1.isdigit():
            continue
        row_no = int(cell1)
        prio = _priority_for_row(row_no)
        if prio is None:
            continue
        rows.append(
            {
                "row_no": row_no,
                "priority": prio,
                "item_text": cell2.strip(),
                "source_text": cell3.strip(),
                "effort": cell4.strip(),
            }
        )
    return rows


def gap_analysis_sha(gap_analysis_path: str) -> str:
    raw = Path(gap_analysis_path).read_bytes()
    return hashlib.sha256(raw).hexdigest()


# ─────────────────────────────────────────────────────────────────────
# Engineering spec loader
# ─────────────────────────────────────────────────────────────────────

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)

_ACCEPTANCE_HEADER_RE = re.compile(
    r"^##\s*Acceptance criteria\s*\n(.*?)(?=^##\s|\Z)", re.MULTILINE | re.DOTALL
)
_INVARIANT_HEADER_RE = re.compile(
    r"^##\s*Invariants.*?\n(.*?)(?=^##\s|\Z)", re.MULTILINE | re.DOTALL
)
_NUMBERED_ITEM_RE = re.compile(r"^\s*\d+\.\s+(.+?)$", re.MULTILINE)
_INVARIANT_BULLET_RE = re.compile(r"^\s*-\s+\*\*?I\d+\*?\*?\.\s+(.+?)$", re.MULTILINE)


def load_engineering_spec(spec_path: str) -> dict[str, Any]:
    """Parse a single docs/remediation/specs/*.md file.

    Returns {spec_id, gap_section, priority, item_type, affected_files,
             affected_tests, blocked_by, spec_md, acceptance_criteria,
             invariants}.

    Frontmatter is YAML. Acceptance criteria + invariants are extracted
    from the markdown body by header → numbered/bulleted list.
    """
    text = Path(spec_path).read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError(f"{spec_path}: missing YAML frontmatter")

    fm = yaml.safe_load(m.group(1)) or {}
    body = m.group(2)

    accept_match = _ACCEPTANCE_HEADER_RE.search(body)
    accept_block = accept_match.group(1) if accept_match else ""
    acceptance = [
        item.strip() for item in _NUMBERED_ITEM_RE.findall(accept_block)
    ]

    inv_match = _INVARIANT_HEADER_RE.search(body)
    inv_block = inv_match.group(1) if inv_match else ""
    # Try the strict I<n> bullet pattern first; fall back to any bullet.
    invariants = [
        item.strip() for item in _INVARIANT_BULLET_RE.findall(inv_block)
    ]
    if not invariants:
        invariants = [
            line.lstrip("- ").strip()
            for line in inv_block.splitlines()
            if line.strip().startswith("- ")
        ]

    return {
        "spec_id": fm.get("spec_id"),
        "gap_section": fm.get("gap_section", ""),
        "priority": fm.get("priority"),
        "item_type": fm.get("item_type"),
        "affected_files": fm.get("affected_files", []) or [],
        "affected_tests": fm.get("affected_tests", []) or [],
        "blocked_by": fm.get("blocked_by", []) or [],
        "spec_path": spec_path,
        "spec_md": body,
        "acceptance_criteria": acceptance,
        "invariants": invariants,
    }


# ─────────────────────────────────────────────────────────────────────
# WorkItem hydration
# ─────────────────────────────────────────────────────────────────────


def _work_item_id(spec_id: str, affected_files: list[str]) -> str:
    """Stable hash for idempotency. spec_id + first affected file path."""
    anchor = affected_files[0] if affected_files else ""
    raw = f"{spec_id}::{anchor}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def extract_work_items(specs_dir: str) -> list[WorkItem]:
    """Read every docs/remediation/specs/*.md; emit a WorkItem per file.

    Items are NOT sorted here — prioritizer.py does the topological sort.
    """
    items: list[WorkItem] = []
    for spec_path in sorted(Path(specs_dir).glob("*.md")):
        spec = load_engineering_spec(str(spec_path))
        spec_id = spec["spec_id"]
        if not spec_id:
            continue
        wi: WorkItem = {
            "id": _work_item_id(spec_id, spec["affected_files"]),
            "spec_id": spec_id,
            "gap_section": spec["gap_section"],
            "priority": spec["priority"],
            "item_type": spec["item_type"],
            "affected_files": spec["affected_files"],
            "affected_tests": spec["affected_tests"],
            "spec_path": spec["spec_path"],
            "spec_md": spec["spec_md"],
            "acceptance_criteria": spec["acceptance_criteria"],
            "invariants": spec["invariants"],
            "blocked_by": spec["blocked_by"],
            "status": "pending",
            "attempts": 0,
            "history": [],
            "content_hash": None,
            "verify_plan": None,
            "verify_report": None,
            "quarantine_reason": None,
        }
        items.append(wi)
    return items
