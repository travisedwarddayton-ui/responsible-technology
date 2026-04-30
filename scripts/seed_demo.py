"""Seed 5 demo personas with bindings + history so the chat UI has
realistic things to talk about.

Personas:
  1. Alice  — clean, low utilisation, healthy affordability
  2. Bob    — loss-chaser (R023 LOSS_CHASE candidate)
  3. Carol  — structurer (R121 STRUCTURING_SUSPECT candidate)
  4. David  — KYC expired (R111 KYC_EXPIRED, Tier 1)
  5. Erin   — recent self-exclusion lifted (R061 RECENT_SE candidate)

For each: identity.person + 1 wallet.account + 1 platform.binding to a
demo operator + 1 credit.facility + 30 days of activity rows that match
the persona pattern.

Idempotent: uses fixed UUIDs for personas + operator. Re-running clears
only the demo rows then re-inserts.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import sys
import uuid
from decimal import Decimal

# Allow `python -m scripts.seed_demo` from anywhere
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from vm.db import cursor

random.seed(42)

# ── Fixed UUIDs (idempotent re-runs) ─────────────────────────────────────

OPERATOR_ID  = uuid.UUID("00000000-0000-0000-0000-000000000001")
PERSONAS = {
    "alice": uuid.UUID("00000000-0000-0000-0000-0000000000a1"),
    "bob":   uuid.UUID("00000000-0000-0000-0000-0000000000b2"),
    "carol": uuid.UUID("00000000-0000-0000-0000-0000000000c3"),
    "david": uuid.UUID("00000000-0000-0000-0000-0000000000d4"),
    "erin":  uuid.UUID("00000000-0000-0000-0000-0000000000e5"),
}

OP_NAME = "DemoSportsbook"


def _ensure_operator(cur):
    cur.execute("""
        INSERT INTO platform.operator
          (operator_id, operator_name, operator_type, jurisdiction_code, status)
        VALUES (%s, %s, 'sportsbook', 'US-NJ', 'live')
        ON CONFLICT (operator_id) DO NOTHING
    """, (str(OPERATOR_ID), OP_NAME))


def _wipe_persona(cur, person_id: uuid.UUID):
    """Delete all data for one persona — order matters (FK chain)."""
    pid = str(person_id)
    cur.execute("DELETE FROM activity.bet         WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM activity.deposit     WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM activity.withdrawal  WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM activity.session     WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM rg.player_limits     WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM rg.self_exclusion    WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM rg.affordability_assessment WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM rg.harm_signal       WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM compliance.case      WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM compliance.dsr       WHERE person_id = %s", (pid,))
    cur.execute("""
        DELETE FROM credit.limit_event
        WHERE facility_id IN (SELECT facility_id FROM credit.facility WHERE person_id = %s)
    """, (pid,))
    cur.execute("""
        DELETE FROM credit.drawdown
        WHERE facility_id IN (SELECT facility_id FROM credit.facility WHERE person_id = %s)
    """, (pid,))
    cur.execute("""
        DELETE FROM credit.rule_shadow_log
        WHERE facility_id IN (SELECT facility_id FROM credit.facility WHERE person_id = %s)
    """, (pid,))
    cur.execute("DELETE FROM credit.facility      WHERE person_id = %s", (pid,))
    cur.execute("""
        DELETE FROM wallet.ledger_entry
        WHERE account_id IN (SELECT account_id FROM wallet.account WHERE person_id = %s)
    """, (pid,))
    cur.execute("DELETE FROM wallet.hold WHERE account_id IN (SELECT account_id FROM wallet.account WHERE person_id = %s)", (pid,))
    cur.execute("DELETE FROM wallet.account       WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM platform.binding     WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM identity.document    WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM identity.device      WHERE person_id = %s", (pid,))
    cur.execute("DELETE FROM identity.person      WHERE person_id = %s", (pid,))


def _create_person(cur, name: str, person_id: uuid.UUID, **overrides):
    fields = {
        "person_id": str(person_id),
        "legal_first_name": name.title(),
        "legal_last_name":  "Demo",
        "date_of_birth":    "1985-06-15",
        "national_id_hash": f"sha256:{name}",
        "country_of_residence": "US",
        "jurisdiction_code":    "US-NJ",
        "kyc_tier":             "tier_2",
        "kyc_status":           "verified",
        "kyc_verified_at":      dt.datetime.utcnow() - dt.timedelta(days=180),
        "kyc_expires_at":       dt.datetime.utcnow() + dt.timedelta(days=180),
        "pep_flag":             False,
        "sanctions_flag":       False,
        "risk_rating":          "low",
        "self_excluded_until":  None,
        "screening_pgsi_score": None,
        "screening_sogs_score": None,
        "safeguarding_alert":   False,
        "self_disclosed_financial_concern": False,
    }
    fields.update(overrides)
    cols = ", ".join(fields)
    placeholders = ", ".join(["%s"] * len(fields))
    cur.execute(
        f"INSERT INTO identity.person ({cols}) VALUES ({placeholders})",
        tuple(fields[k] for k in fields),
    )


def _create_facility(cur, person_id: uuid.UUID, *, limit: int, util_pct: float = 0,
                     affordability: int = 75, status: str = "active"):
    facility_id = uuid.uuid4()
    outstanding = limit * util_pct / 100
    cur.execute("""
        INSERT INTO credit.facility
          (facility_id, person_id, status, currency,
           origination_limit, current_limit, available_credit, outstanding_balance,
           utilisation_pct, apr, repayment_terms_days, affordability_score,
           originated_at, last_reviewed_at, next_review_due)
        VALUES (%s, %s, %s, 'USD', %s, %s, %s, %s, %s, 0, 30, %s,
                %s, %s, %s)
    """, (
        str(facility_id), str(person_id), status,
        limit, limit, limit - outstanding, outstanding, util_pct,
        affordability,
        dt.datetime.utcnow() - dt.timedelta(days=120),
        dt.datetime.utcnow() - dt.timedelta(days=30),
        dt.datetime.utcnow() + dt.timedelta(days=60),
    ))
    return facility_id


def _create_account_and_binding(cur, person_id: uuid.UUID, scopes: tuple = ("read_balance","authorise_bet","settle","draw_credit")):
    account_id = uuid.uuid4()
    cur.execute("""
        INSERT INTO wallet.account
          (account_id, person_id, account_type, currency, balance, available_balance, status)
        VALUES (%s, %s, 'cash', 'USD', 1000, 1000, 'active')
    """, (str(account_id), str(person_id)))
    binding_id = uuid.uuid4()
    cur.execute("""
        INSERT INTO platform.binding
          (binding_id, person_id, operator_id, operator_player_id,
           binding_token_hash, scopes, status, bound_at)
        VALUES (%s, %s, %s, %s, %s, %s, 'active', now())
    """, (
        str(binding_id), str(person_id), str(OPERATOR_ID),
        f"op-player-{person_id.hex[-6:]}",
        f"hash-{binding_id.hex[:12]}",
        list(scopes),
    ))
    return account_id, binding_id


def _bet(cur, person_id, operator_id, binding_id, *, stake: float, status: str,
          when: dt.datetime, funding="cash"):
    cur.execute("""
        INSERT INTO activity.bet
          (person_id, operator_id, binding_id, product_type, market,
           stake, potential_payout, odds, funding_source, credit_drawn,
           status, placed_at, settled_at)
        VALUES (%s, %s, %s, 'sports', 'EPL_match_winner',
                %s, %s, 1.85, %s, 0,
                %s, %s, %s)
    """, (str(person_id), str(operator_id), str(binding_id),
          stake, stake * 1.85, funding, status, when,
          when + dt.timedelta(hours=1) if status != 'pending' else None))


def _deposit(cur, person_id, operator_id, *, amount: float, when: dt.datetime,
             status: str = "completed"):
    cur.execute("""
        INSERT INTO activity.deposit
          (person_id, operator_id, payment_method, amount, currency, status,
           requested_at, completed_at)
        VALUES (%s, %s, 'card', %s, 'USD', %s, %s, %s)
    """, (str(person_id), str(operator_id), amount, status, when,
          when + dt.timedelta(seconds=30) if status == 'completed' else None))


def _session(cur, person_id, operator_id, *, when: dt.datetime, dur_min: int = 60,
             bets: int = 5, net: float = 0):
    cur.execute("""
        INSERT INTO activity.session
          (person_id, operator_id, started_at, ended_at, duration_seconds,
           bets_placed, net_position)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, (str(person_id), str(operator_id), when,
          when + dt.timedelta(minutes=dur_min), dur_min * 60, bets, net))


# ── Persona builders ────────────────────────────────────────────────────

def _seed_alice(cur):
    """Clean: low util, daily healthy play, no signals."""
    pid = PERSONAS["alice"]
    _wipe_persona(cur, pid)
    _create_person(cur, "alice", pid)
    _create_account_and_binding(cur, pid)
    fac = _create_facility(cur, pid, limit=5000, util_pct=15, affordability=85)
    now = dt.datetime.utcnow()
    for d in range(0, 30, 3):
        when = now - dt.timedelta(days=d, hours=20)
        _deposit(cur, pid, OPERATOR_ID, amount=50, when=when)
        _session(cur, pid, OPERATOR_ID, when=when, dur_min=45, bets=4, net=-10)


def _seed_bob(cur):
    """Loss-chaser: 4 deposits within 15 min of losses last 7 days
    (triggers R023 LOSS_CHASE)."""
    pid = PERSONAS["bob"]
    _wipe_persona(cur, pid)
    _create_person(cur, "bob", pid)
    _create_account_and_binding(cur, pid)
    fac = _create_facility(cur, pid, limit=3000, util_pct=60, affordability=55)
    now = dt.datetime.utcnow()
    # 4 chase events in last 7d
    for i in range(4):
        loss_when = now - dt.timedelta(days=i, hours=2)
        _bet(cur, pid, OPERATOR_ID, _binding_for(cur, pid),
             stake=200, status="lost", when=loss_when)
        _deposit(cur, pid, OPERATOR_ID, amount=300,
                 when=loss_when + dt.timedelta(minutes=8))
    # background activity
    for d in range(0, 30, 2):
        _session(cur, pid, OPERATOR_ID, when=now - dt.timedelta(days=d), dur_min=120,
                 bets=8, net=-50)


def _seed_carol(cur):
    """Structurer: 4 deposits at $9,500 in last 7d (triggers R121 STRUCTURING)."""
    pid = PERSONAS["carol"]
    _wipe_persona(cur, pid)
    _create_person(cur, "carol", pid)
    _create_account_and_binding(cur, pid)
    fac = _create_facility(cur, pid, limit=10000, util_pct=20, affordability=70)
    now = dt.datetime.utcnow()
    for i in range(4):
        _deposit(cur, pid, OPERATOR_ID, amount=9500,
                 when=now - dt.timedelta(days=i, hours=4))
    for d in range(0, 14, 2):
        _session(cur, pid, OPERATOR_ID, when=now - dt.timedelta(days=d),
                 dur_min=30, bets=2, net=20)


def _seed_david(cur):
    """KYC expired (Tier 1, R111 KYC_EXPIRED freeze)."""
    pid = PERSONAS["david"]
    _wipe_persona(cur, pid)
    _create_person(cur, "david", pid,
                   kyc_status="expired",
                   kyc_expires_at=dt.datetime.utcnow() - dt.timedelta(days=2))
    _create_account_and_binding(cur, pid)
    _create_facility(cur, pid, limit=2000, util_pct=10, affordability=70,
                     status="frozen")


def _seed_erin(cur):
    """Recent self-exclusion lifted < 90d (triggers R061 RECENT_SE)."""
    pid = PERSONAS["erin"]
    _wipe_persona(cur, pid)
    _create_person(cur, "erin", pid)
    _create_account_and_binding(cur, pid)
    _create_facility(cur, pid, limit=4000, util_pct=25, affordability=60)
    now = dt.datetime.utcnow()
    cur.execute("""
        INSERT INTO rg.self_exclusion
          (person_id, scope, duration, started_at, ends_at, reason_category)
        VALUES (%s, 'platform_wide', 'P3M',
                %s, %s, 'voluntary')
    """, (str(PERSONAS["erin"]),
          now - dt.timedelta(days=120),
          now - dt.timedelta(days=30)))   # ended 30d ago < 90d ⇒ R061 fires
    for d in range(0, 14, 2):
        _session(cur, PERSONAS["erin"], OPERATOR_ID,
                 when=now - dt.timedelta(days=d), dur_min=60, bets=3, net=-30)


# ── Helpers ─────────────────────────────────────────────────────────────

def _binding_for(cur, person_id):
    cur.execute(
        "SELECT binding_id FROM platform.binding WHERE person_id = %s LIMIT 1",
        (str(person_id),),
    )
    row = cur.fetchone()
    return row["binding_id"] if row else None


# ── Entrypoint ──────────────────────────────────────────────────────────

def run() -> dict[str, str]:
    """Seed all 5 personas. Returns map of name → person_id."""
    # Spec §6.2: bind a purpose so the identity.person RLS policy permits
    # the seed inserts/deletes. Seeding is administrative KYC bootstrap.
    from vm.compliance import with_purpose
    with cursor() as cur, with_purpose(cur, "kyc_verification"):
        _ensure_operator(cur)
        _seed_alice(cur)
        _seed_bob(cur)
        _seed_carol(cur)
        _seed_david(cur)
        _seed_erin(cur)
    print(f"   personas: {sorted(PERSONAS)}")
    return {k: str(v) for k, v in PERSONAS.items()}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
