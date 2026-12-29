"""Password login for the online version: one password, a signed cookie, no accounts."""
from __future__ import annotations

import hashlib
import hmac
import time

COOKIE = "journal"
MAX_AGE = 180 * 86400
MAX_FAILURES = 10


class Login:
    def __init__(self, password: str) -> None:
        # Slow on purpose. A new password makes every existing cookie invalid.
        self._key = self._derive(password)

    @staticmethod
    def _derive(password: str) -> bytes:
        return hashlib.scrypt(password.encode(), salt=b"trem-journal", n=2**14, r=8, p=1)

    def matches(self, password: str) -> bool:
        return hmac.compare_digest(self._derive(password), self._key)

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
