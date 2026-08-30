from __future__ import annotations

"""Web control authentication facade; delegates cryptography to fleet_protocol."""
import hmac
from fleet_protocol import HMACAuthenticator, AuthenticationError


class APIAuthenticator:
    def __init__(self, secret: str | bytes):
        self._auth = HMACAuthenticator(secret)

    @property
    def secret(self):
        return self._auth.secret

    def sign(self, request):
        return self._auth.sign(request)

    def verify(self, request):
        return self._auth.verify(request)

    def pack(self, request_id, method, params=None, nonce=None, timestamp=None):
        return self._auth.pack(request_id, method, params, nonce, timestamp)

    def constant_time_equal(self, a, b):
        return hmac.compare_digest(str(a), str(b))
