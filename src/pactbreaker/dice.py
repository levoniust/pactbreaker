"""Cryptographic dice: HMAC-SHA256(key, counter) as a byte stream, rejection sampling.

The stream is the concatenation of 32-byte blocks HMAC-SHA256(key, block_number), with
the block number as an 8-byte big-endian counter. `position` counts the bytes taken
from the stream, so the same key and the same position replay the same results for the
same sequence of calls. Players see results, never the source (PLAN.md section 2).
"""

from __future__ import annotations

import hashlib
import hmac
import operator
import os
from collections.abc import Iterable

_KEY_BYTES = 32
_BLOCK_BYTES = 32


def _check_key(key: bytes) -> bytes:
    if isinstance(key, (bytearray, memoryview)):
        key = bytes(key)
    if not isinstance(key, bytes):
        raise TypeError("key must be bytes")
    if len(key) != _KEY_BYTES:
        raise ValueError(f"key must be exactly {_KEY_BYTES} bytes, got {len(key)}")
    return key


def _check_position(position: int) -> int:
    p = operator.index(position)
    if p < 0:
        raise ValueError("position must not be negative")
    return p


class SecretDice:
    """Dice from cryptographic randomness, started from a secret 32-byte key.

    Every roll is independent and every face is equally likely. Same key and position
    give the same results; `position` counts the stream bytes consumed so far.
    """

    def __init__(self, key: bytes, position: int = 0):
        self.key = _check_key(key)
        self.position = _check_position(position)
        self._buf = b""
        self._loaded = -1  # which block is in _buf

    @classmethod
    def fresh(cls) -> SecretDice:
        """A new pair of dice with a key from the operating system."""
        return cls(os.urandom(_KEY_BYTES))

    def fingerprint(self) -> str:
        """SHA-256 of the key, hex. Safe to publish: the game records it at the start
        and reveals the key at the end, so anyone can check the rolls were honest."""
        return hashlib.sha256(self.key).hexdigest()

    def _byte(self) -> int:
        index, offset = divmod(self.position, _BLOCK_BYTES)
        if index != self._loaded:
            self._buf = hmac.new(self.key, index.to_bytes(8, "big"), hashlib.sha256).digest()
            self._loaded = index
        byte = self._buf[offset]
        self.position += 1
        return byte

    def below(self, n: int) -> int:
        """Exactly uniform 0..n-1, by rejection sampling; advances position."""
        n = operator.index(n)
        if n < 1:
            raise ValueError("n must be at least 1")
        if n == 1:
            return 0
        bits = (n - 1).bit_length()
        width = (bits + 7) // 8
        shift = width * 8 - bits
        while True:
            value = 0
            for _ in range(width):
                value = (value << 8) | self._byte()
            value >>= shift
            if value < n:
                return value

    def roll(self, count: int) -> list[int]:
        """`count` dice in 1..6, in rolled order."""
        count = operator.index(count)
        if count < 0:
            raise ValueError("count must not be negative")
        return [self.below(6) + 1 for _ in range(count)]


class ScriptedDice:
    """For tests: fixed results, error when used up."""

    def __init__(self, rolls: Iterable[int] = (), picks: Iterable[int] = ()):
        self._rolls = list(rolls)
        self._picks = list(picks)
        for r in self._rolls:
            r = operator.index(r)
            if not 1 <= r <= 6:
                raise ValueError(f"scripted roll must be a die face 1..6, got {r}")
        for p in self._picks:
            p = operator.index(p)
            if p < 0:
                raise ValueError(f"scripted pick must not be negative, got {p}")

    def fingerprint(self) -> str:
        return "scripted"

    def roll(self, count: int) -> list[int]:
        count = operator.index(count)
        if count < 0:
            raise ValueError("count must not be negative")
        if len(self._rolls) < count:
            raise ValueError(f"ScriptedDice ran out of rolls: asked for {count}, left {len(self._rolls)}")
        out = self._rolls[:count]
        del self._rolls[:count]
        return out

    def below(self, n: int) -> int:
        n = operator.index(n)
        if n < 1:
            raise ValueError("n must be at least 1")
        if not self._picks:
            raise ValueError("ScriptedDice ran out of picks")
        pick = self._picks.pop(0)
        if pick >= n:
            raise ValueError(f"scripted pick {pick} is not below {n}")
        return pick