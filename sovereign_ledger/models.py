"""Pure data classes and monetary conversion helpers. No database imports."""

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_DOWN


@dataclass
class Account:
    code: str
    name: str
    type: str  # 'asset' | 'liability' | 'equity' | 'revenue' | 'expense'
    description: str = ""
    id: int | None = None
    created_at: str = ""


@dataclass
class JournalLine:
    account_id: int
    debit_cents: int   # exactly one of these is nonzero
    credit_cents: int
    memo: str = ""
    id: int | None = None


@dataclass
class JournalEntry:
    entry_date: str   # "YYYY-MM-DD"
    description: str
    lines: list[JournalLine] = field(default_factory=list)
    reference: str = ""
    id: int | None = None
    posted_at: str = ""
    chain_hash: str = ""  # SHA-256 hash chaining this entry to the previous one


VALID_ACCOUNT_TYPES = frozenset({"asset", "liability", "equity", "revenue", "expense"})

# Account types whose normal balance is debit (increases with DR)
DEBIT_NORMAL = frozenset({"asset", "expense"})
# Account types whose normal balance is credit (increases with CR)
CREDIT_NORMAL = frozenset({"liability", "equity", "revenue"})


def cents_to_decimal(cents: int) -> Decimal:
    """Convert integer cents to a two-decimal-place Decimal."""
    return Decimal(cents) / Decimal(100)


def decimal_to_cents(amount) -> int:
    """
    Convert a human-readable amount (Decimal, str, float, or int) to integer cents.
    Raises ValueError if the result is negative or has more than 2 decimal places.
    """
    d = Decimal(str(amount))
    if d < 0:
        raise ValueError(f"Amount must be non-negative, got {amount}")
    # Check for more than 2 decimal places
    quantized = d.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if quantized != d:
        raise ValueError(
            f"Amount {amount} has more than 2 decimal places"
        )
    return int(quantized * 100)
