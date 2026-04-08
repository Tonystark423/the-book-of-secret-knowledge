"""Tamper-evident hash-chain for the journal ledger.

Each journal entry stores a SHA-256 hash that covers:
  - its own fields (id, entry_date, description, reference, posted_at)
  - its journal lines (id, account_id, debit, credit, memo), sorted by line id
  - the previous entry's chain_hash  (or GENESIS_HASH for the very first entry)

Modifying any field or line after posting will break the chain and be detected
by verify_chain().
"""

import hashlib
import json
import sqlite3
from dataclasses import dataclass

GENESIS_HASH = "0" * 64  # sentinel prev_hash used for the first entry


@dataclass
class ChainVerificationResult:
    ok: bool
    total_entries: int
    first_tampered_id: int | None
    message: str


def compute_entry_hash(
    entry_id: int,
    entry_date: str,
    description: str,
    reference: str,
    posted_at: str,
    lines: list[dict],
    prev_hash: str,
) -> str:
    """
    Return the SHA-256 hex digest for one journal entry.

    ``lines`` must be a list of dicts with keys id, account_id, debit,
    credit, memo — already sorted by ascending line id.
    """
    payload = {
        "id": entry_id,
        "entry_date": entry_date,
        "description": description,
        "reference": reference,
        "posted_at": posted_at,
        "lines": [
            {
                "id": ln["id"],
                "account_id": ln["account_id"],
                "debit": ln["debit"],
                "credit": ln["credit"],
                "memo": ln["memo"],
            }
            for ln in lines
        ],
        "prev_hash": prev_hash,
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def verify_chain(conn: sqlite3.Connection) -> ChainVerificationResult:
    """
    Walk every journal entry in ascending id order, recompute each chain hash,
    and compare it to the stored value.  Returns a result describing the outcome.
    """
    entries = conn.execute(
        "SELECT id, entry_date, description, reference, posted_at, chain_hash "
        "FROM journal_entries ORDER BY id"
    ).fetchall()

    if not entries:
        return ChainVerificationResult(
            ok=True,
            total_entries=0,
            first_tampered_id=None,
            message="No entries to verify.",
        )

    prev_hash = GENESIS_HASH

    for entry in entries:
        lines = conn.execute(
            "SELECT id, account_id, debit, credit, memo "
            "FROM journal_lines WHERE journal_entry_id = ? ORDER BY id",
            (entry["id"],),
        ).fetchall()

        expected = compute_entry_hash(
            entry_id=entry["id"],
            entry_date=entry["entry_date"],
            description=entry["description"],
            reference=entry["reference"],
            posted_at=entry["posted_at"],
            lines=[dict(ln) for ln in lines],
            prev_hash=prev_hash,
        )

        stored = entry["chain_hash"]
        if stored != expected:
            return ChainVerificationResult(
                ok=False,
                total_entries=len(entries),
                first_tampered_id=entry["id"],
                message=(
                    f"Chain broken at entry #{entry['id']}: "
                    "stored hash does not match recomputed hash."
                ),
            )
        prev_hash = stored

    n = len(entries)
    noun = "entry" if n == 1 else "entries"
    return ChainVerificationResult(
        ok=True,
        total_entries=n,
        first_tampered_id=None,
        message=f"All {n} {noun} verified. Chain is intact.",
    )
