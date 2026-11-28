"""
JWTs that belong to a server-side session (see users.sessions).

Both carry `sid` (the session). The refresh token also carries `rid`, a random
value whose fingerprint the session keeps: only the newest refresh token of a
session matches it. Unlike simplejwt's RefreshToken these write nothing to the
database; revocation lives in the session store.
"""

from __future__ import annotations

from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import Token

SESSION_CLAIM = "sid"
REFRESH_ID_CLAIM = "rid"


class SessionAccessToken(Token):
    token_type = "access"
    lifetime = api_settings.ACCESS_TOKEN_LIFETIME


class SessionRefreshToken(Token):
    token_type = "refresh"
    lifetime = api_settings.REFRESH_TOKEN_LIFETIME  # the session's absolute maximum age
