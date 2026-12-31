"""Password login for the online version: one password, a signed cookie, no accounts."""
from __future__ import annotations

import hashlib
import hmac
import os
import time

COOKIE = "journal"
MAX_AGE = 180 * 86400
MAX_FAILURES = 10


MIN_LENGTH = 8


class Login:
    def __init__(self, secret: bytes) -> None:
        """secret is what new_secret() made: 16 bytes of salt, then the key."""
        self._salt, self._key = secret[:16], secret[16:]

    @staticmethod
    def _derive(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)  # slow on purpose

    @classmethod
    def new_secret(cls, password: str, salt: bytes | None = None) -> bytes:
        salt = salt or os.urandom(16)
        return salt + cls._derive(password, salt)

    @classmethod
    def from_password(cls, password: str) -> Login:
        """The same password gives the same login after every restart. A new one makes every cookie invalid."""
        return cls(cls.new_secret(password, b"trem-journal-env"))

    def matches(self, password: str) -> bool:
        return hmac.compare_digest(self._derive(password, self._salt), self._key)

    def _sign(self, expires: str) -> str:
        return hmac.new(self._key, expires.encode(), hashlib.sha256).hexdigest()

    def cookie(self) -> str:
        expires = str(int(time.time()) + MAX_AGE)
        return f"{expires}.{self._sign(expires)}"

    def valid(self, cookie: str | None) -> bool:
        expires, _, signature = (cookie or "").partition(".")
        if not (expires.isascii() and expires.isdigit() and signature.isascii()):
            return False
        return hmac.compare_digest(signature, self._sign(expires)) and int(expires) > time.time()
