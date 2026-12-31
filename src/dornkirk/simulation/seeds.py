"""Deterministic domain-separated seed derivation for simulation runs.

Derivation algorithm (seed derivation version 1):

1. Build a compact JSON array:
   ``["dornkirk-simulation-seed-v1", master_seed, purpose, *parts]``
   encoded as UTF-8 with ``ensure_ascii=True``, sorted-free array order
   preserved, and separators ``(",", ":")``.
2. Compute SHA-256 over those bytes with the standard library.
3. Return the first 8 digest bytes interpreted as a big-endian unsigned 64-bit
   integer, masked to 63 bits (``0`` through ``2**63 - 1``). The 63-bit bound
   keeps every derived seed a non-negative signed 64-bit SQLite INTEGER so
   pairing provenance seeds can be persisted by the real SQLite adapter.

This is independent of ``PYTHONHASHSEED``, Python's global random generator,
the clock, and the filesystem. The purpose string domain-separates pairing
seeds from dummy-result seeds and from any future simulation seed stream.
"""

from __future__ import annotations

import hashlib
import json

SEED_DERIVATION_VERSION = 1
_SEED_DOMAIN = "dornkirk-simulation-seed-v1"

PAIRING_SEED_PURPOSE = "pairing-seed"
DUMMY_RESULT_SEED_PURPOSE = "dummy-result"


def derive_seed(master_seed: int, purpose: str, *parts: str | int) -> int:
    """Derive a stable unsigned 64-bit seed from ``master_seed`` and context.

    ``purpose`` must be a non-empty string and every part must be a string or
    integer (booleans are rejected). The same inputs always produce the same
    seed across Python releases and processes.
    """

    if isinstance(master_seed, bool) or not isinstance(master_seed, int):
        raise TypeError("master_seed must be an integer")
    if not isinstance(purpose, str) or not purpose:
        raise ValueError("purpose must be a non-empty string")
    for part in parts:
        if isinstance(part, bool) or not isinstance(part, (str, int)):
            raise TypeError("seed derivation parts must be strings or integers")
    payload = json.dumps(
        [_SEED_DOMAIN, master_seed, purpose, *parts],
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


def derive_pairing_seed(master_seed: int, division_key: str, round_number: int) -> int:
    """Derive the fallback seeded-random pairing seed for one division round."""

    return derive_seed(
        master_seed,
        PAIRING_SEED_PURPOSE,
        division_key,
        round_number,
    )
