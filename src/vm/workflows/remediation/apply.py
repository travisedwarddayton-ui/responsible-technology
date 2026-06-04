"""Apply-mode primitives — small, focused, testable.

Each function takes inputs (spec_md, paths, etc.) and returns the
pending diff or the resulting artifact, but does NOT write to disk
unless explicitly called with `apply=True`. The routing nodes are
responsible for sequencing: compute → verify-plan → apply (if not
dry-run) → record.

Five primitives:

  parse_diff_blocks(spec_md)            → list[DiffBlock]
  apply_diff_block(path, block)         → writes file in-place
  find_next_migration_number(dir)       → int (008, 009, …)
  write_migration_file(dir, num, sql)   → Path
  append_to_human_review_queue(path, …) → None

Qwen HTTP call lives in qwen.py since it has its own network failure
modes; keeping it separate keeps this module deterministic + unit-
testable without network.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


# ─────────────────────────────────────────────────────────────────────
# Diff block parser
# ─────────────────────────────────────────────────────────────────────

# Each spec body contains zero or more fenced ```diff blocks. We do not
# implement full unified-diff semantics — the specs use a simple
# "before/after" idiom with `- ` removed lines and `+ ` added lines.
# We collect those into find/replace pairs scoped to a target file.

_DIFF_FENCE_RE = re.compile(r"```diff\n(.*?)\n```", re.DOTALL)
_TARGET_HEADER_RE = re.compile(r"###\s+(?:Edit\s+\d+\s+[—\-]\s+)?`?([^\s`]+)`?", re.IGNORECASE)


@dataclass
class DiffBlock:
    target_path: str | None    # inferred from preceding ### header
    minus_lines: list[str]
    plus_lines: list[str]
    raw: str

    @property
    def before(self) -> str:
        return "\n".join(self.minus_lines)

    @property
    def after(self) -> str:
        return "\n".join(self.plus_lines)


def _split_diff_line(prefix: str, line: str) -> str | None:
    """Strict unified-diff parser. `-content` and `+content`; the marker
    is stripped, the remainder (including indentation) is preserved
    verbatim. Skip diff-header lines like `--- a/...` or `+++ b/...`."""
    if not line.startswith(prefix):
        return None
    if line.startswith(prefix * 3):
        return None
    return line[len(prefix):]


def parse_diff_blocks(spec_md: str) -> list[DiffBlock]:
    """Return one DiffBlock per fenced ```diff block in the spec body.

    target_path is inferred by scanning backward for the nearest ###
    header that contains a file path (matched by _TARGET_HEADER_RE).
    Blocks without an inferred target return target_path=None; callers
    should fall back to the WorkItem's affected_files[0].
    """
    blocks: list[DiffBlock] = []
    header_anchors: list[tuple[int, str]] = []
    for m in _TARGET_HEADER_RE.finditer(spec_md):
        target = m.group(1)
        if "/" in target or "." in target:
            header_anchors.append((m.start(), target))

    for m in _DIFF_FENCE_RE.finditer(spec_md):
        body = m.group(1)
        minus: list[str] = []
        plus: list[str] = []
        for ln in body.splitlines():
            stripped_minus = _split_diff_line("-", ln)
            if stripped_minus is not None:
                minus.append(stripped_minus)
                continue
            stripped_plus = _split_diff_line("+", ln)
            if stripped_plus is not None:
                plus.append(stripped_plus)
                continue
        target = None
        for off, t in header_anchors:
            if off < m.start():
                target = t
            else:
                break
        blocks.append(
            DiffBlock(
                target_path=target,
                minus_lines=minus,
                plus_lines=plus,
                raw=body,
            )
        )
    return blocks


def apply_diff_block(repo_root: Path, block: DiffBlock) -> bool:
    """Surgical find/replace. Fails closed if the before-text isn't an
    exact substring (per memory: mechanical edits never retry creatively)."""
    if block.target_path is None:
        return False
    path = repo_root / block.target_path
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    if block.before and block.before in text:
        new_text = text.replace(block.before, block.after, 1)
        path.write_text(new_text, encoding="utf-8")
        return True
    return False


# ─────────────────────────────────────────────────────────────────────
# Migration writer
# ─────────────────────────────────────────────────────────────────────

_MIGRATION_NUM_RE = re.compile(r"^(\d{3})_.+\.sql$")


def find_next_migration_number(migrations_dir: Path) -> int:
    """Scan migrations/ for the highest 3-digit prefix; return next."""
    if not migrations_dir.is_dir():
        return 1
    nums = []
    for f in migrations_dir.iterdir():
        m = _MIGRATION_NUM_RE.match(f.name)
        if m:
            nums.append(int(m.group(1)))
    return (max(nums) + 1) if nums else 1


def write_migration_file(
    migrations_dir: Path,
    num: int,
    slug: str,
    sql: str,
) -> Path:
    """Write a numbered migration file. Idempotent: if a file with the
    same number+slug already exists with identical content, no-op."""
    migrations_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{num:03d}_{slug}.sql"
    path = migrations_dir / fname
    if path.exists() and path.read_text(encoding="utf-8") == sql:
        return path
    path.write_text(sql, encoding="utf-8")
    return path


# ─────────────────────────────────────────────────────────────────────
# Human-review queue
# ─────────────────────────────────────────────────────────────────────


def append_to_human_review_queue(
    queue_path: Path,
    spec_id: str,
    gap_section: str,
    spec_path: str,
    summary: str,
) -> None:
    """Append a triage block to docs/human-review-queue.md.
    Creates the file with a header on first write. Idempotent on
    (spec_id, gap_section) — duplicate entries are suppressed."""
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    if not queue_path.exists():
        queue_path.write_text(
            "# Human review queue\n\n"
            "Items routed here by the remediation graph for human action. "
            "Items are appended; never auto-removed.\n",
            encoding="utf-8",
        )
    existing = queue_path.read_text(encoding="utf-8")
    marker = f"<!-- spec_id={spec_id} -->"
    if marker in existing:
        return  # idempotent
    block = (
        f"\n## {spec_id} — {gap_section}\n"
        f"{marker}\n\n"
        f"- **spec:** `{spec_path}`\n"
        f"- **summary:** {summary}\n"
    )
    queue_path.write_text(existing + block, encoding="utf-8")
