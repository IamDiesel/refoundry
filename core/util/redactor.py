# -*- coding: utf-8 -*-
"""core.util.redactor — Schwärzung sensitiver Schlüssel, Header und Tokens vor Schreibvorgängen.

Stellt sicher, dass Zugangsdaten, Passwörter, API-Keys, Cookies und Bearer-/JWT-Tokens niemals
im Klartext in Zustands-, Mess- oder Befunddateien landen. Request-Bodies werden separat durch
``persist_request_bodies=False`` unterdrückt; dieses Modul bildet die zweite Sicherungsschicht.
"""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|[._\-])("
    r"password|passwd|pwd|passcode|pin|"
    r"secret|client_secret|app_secret|private_key|"
    r"token|access_token|refresh_token|id_token|auth_token|csrf_token|fcm_token|"
    r"authorization|proxy-authorization|"
    r"cookie|set-cookie|xsrf|csrf|"
    r"api_key|apikey|x-api-key|auth|credential|credentials|session_id|sid"
    r")$",
    re.IGNORECASE,
)

_BEARER_BASIC_RE = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}\b", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*")
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api_key|apikey|access_token|refresh_token|id_token|auth_token|token|password|passwd|secret|client_secret|session_id)=)([^&\s'\"]+)",
    re.IGNORECASE,
)


def is_sensitive_key(key: Any) -> bool:
    s = str(key or "").strip()
    if not s:
        return False
    low = s.lower()
    if low in (
        "password", "passwd", "pwd", "pass", "passcode", "pin",
        "secret", "token", "accesstoken", "refreshtoken", "idtoken",
        "authorization", "cookie", "set-cookie", "apikey", "api_key",
        "x-api-key", "session", "session_id", "jwt", "credential", "credentials",
    ):
        return True
    return bool(_SENSITIVE_KEY_RE.search(s))


def sanitize_text_line(text: Any) -> str:
    s = str(text or "")
    s = _BEARER_BASIC_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", s)
    s = _JWT_RE.sub(REDACTED, s)
    s = _QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", s)
    return s


def redact_obj(obj: Any, *, key_hint: str = "", _depth: int = 0) -> Any:
    """Gibt eine rekursiv geschwärzte Kopie von ``obj`` zurück."""
    if _depth > 24:
        return REDACTED if is_sensitive_key(key_hint) else str(obj)
    if key_hint and is_sensitive_key(key_hint):
        if isinstance(obj, (dict, list, tuple)):
            # Strukturelle Typen rekursiv oder vollständig schwärzen
            pass
        elif obj not in (None, "", 0, False):
            return REDACTED
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            ks = str(k)
            if is_sensitive_key(ks) and v not in (None, "", False):
                if isinstance(v, dict):
                    out[k] = {sk: REDACTED for sk in v.keys()}
                elif isinstance(v, (list, tuple)):
                    out[k] = [REDACTED for _ in v]
                else:
                    out[k] = REDACTED
            else:
                out[k] = redact_obj(v, key_hint=ks, _depth=_depth + 1)
        return out
    if isinstance(obj, list):
        return [redact_obj(x, key_hint=key_hint, _depth=_depth + 1) for x in obj]
    if isinstance(obj, tuple):
        return [redact_obj(x, key_hint=key_hint, _depth=_depth + 1) for x in obj]
    if isinstance(obj, bytes):
        return REDACTED if is_sensitive_key(key_hint) else f"<{len(obj)} bytes>"
    if isinstance(obj, str):
        return sanitize_text_line(obj)
    return obj
