"""Delegate Django's signed-in cookie session to a short-lived assistant bearer.

The browser calls ``issue`` (CSRF-protected, exact Origin). Every connector request then rechecks
the grant, the server-side session it came from (same user, same password hash) and the
application's current scope for that user. Signing out revokes the session's grants and notifies
Tavrego. Use a server-side session engine (database, cache or file); signed-cookie sessions
cannot be checked or revoked by the server.
"""

import base64
import hashlib
import re
import secrets
from datetime import timedelta
from importlib import import_module
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver
from django.http import JsonResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_POST

from . import changes, jsondata
from .core import Session, tavrego, timestamp
from .models import DelegationGrant

TOKEN = r"[A-Za-z0-9_-]{43}"
FORBIDDEN = "This page may not request an assistant credential."


def _database():
    return getattr(settings, "TAVREGO_DATABASE", "default")


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cipher(secret: str) -> AESGCM:
    return AESGCM(hashlib.sha256(b"tavrego-django.delegation.v1\x00" + secret.encode("utf-8")).digest())


def _seal(session_key: str, token_hash: str) -> str:
    nonce = secrets.token_bytes(12)
    sealed = _cipher(settings.SECRET_KEY).encrypt(nonce, session_key.encode("utf-8"), token_hash.encode("ascii"))
    return base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def _open(value: str, token_hash: str):
    raw = base64.urlsafe_b64decode(value.encode("ascii"))
    for secret in [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]:
        try:
            return _cipher(secret).decrypt(raw[:12], raw[12:], token_hash.encode("ascii")).decode("utf-8")
        except (InvalidTag, ValueError):
            continue
    return None


def _settings():
    origins = getattr(settings, "TAVREGO_ALLOWED_ORIGINS", None)
    lifetime = getattr(settings, "TAVREGO_DELEGATION_LIFETIME", 300)
    if not isinstance(origins, (list, tuple)) or not origins or type(lifetime) is not int or not 30 <= lifetime <= 300:
        raise ValueError("Configure exact delegation origins and a lifetime of 30 to 300 seconds.")
    for origin in origins:
        parts = urlsplit(origin) if isinstance(origin, str) else None
        if not parts or parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query or parts.fragment \
                or f"{parts.scheme}://{parts.netloc}" != origin:
            raise ValueError("Configure exact HTTP or HTTPS delegation origins.")
    if settings.SESSION_ENGINE == "django.contrib.sessions.backends.signed_cookies":
        raise ValueError("Cookie delegation needs a server-side session engine.")
    return origins, lifetime


def _reply(status, body):
    response = JsonResponse(body, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _scope(user):
    resolver = tavrego.delegation_resolver
    if resolver is None or user is None or not user.is_active:
        return None
    scope = resolver(user)
    return scope if scope is not None and jsondata.valid_id(scope.tenant_id) and jsondata.valid_id(scope.user_id) else None


@require_POST
def issue(request):
    """Mount inside your CSRF-protected URLs, e.g. path("tavrego/delegation", issue). Send the
    X-CSRFToken header from the page that loads the assistant."""
    try:
        origins, lifetime = _settings()
        if request.headers.get("Origin") not in origins:
            return _reply(403, {"error": FORBIDDEN})
        session_key = request.session.session_key
        if not request.user.is_authenticated or not session_key:
            return _reply(401, {"error": "Sign in again."})
        scope = _scope(request.user)
        if scope is None:
            return _reply(401, {"error": "Sign in again."})
        token = secrets.token_urlsafe(32)
        token_hash = _sha256(token)
        expires_at = min(timezone.now() + timedelta(seconds=lifetime), request.session.get_expiry_date())
        DelegationGrant.objects.using(_database()).create(
            token_hash=token_hash, session_hash=_sha256(session_key), encrypted_session=_seal(session_key, token_hash),
            user_key=str(request.user.pk), tenant_id=scope.tenant_id, user_id=scope.user_id, expires_at=expires_at)
        return _reply(200, {"token": token, "expiresAt": timestamp(expires_at)})
    except Exception:  # never leak configuration or database details to the browser
        return _reply(503, {"error": "The request could not be completed."})



def verify(token: str):
    """The current session behind a delegated bearer, or None. Runs on every connector request."""
    if not isinstance(token, str) or not re.fullmatch(TOKEN, token):
        return None
    token_hash = _sha256(token)
    grant = DelegationGrant.objects.using(_database()).filter(token_hash=token_hash, expires_at__gt=timezone.now()).first()
    if grant is None:
        return None
    session_key = _open(grant.encrypted_session, token_hash)
    if session_key is None or not constant_time_compare(_sha256(session_key), grant.session_hash):
        return None
    store = import_module(settings.SESSION_ENGINE).SessionStore(session_key=session_key)
    data = store.load()
    User = get_user_model()
    if str(data.get(SESSION_KEY)) != grant.user_key or BACKEND_SESSION_KEY not in data:
        return None
    user = User._default_manager.filter(pk=User._meta.pk.to_python(data[SESSION_KEY])).first()
    # Django ends a session after a password change; its assistant credentials end with it.
    if user is None or not user.is_active or not _hash_matches(user, data.get(HASH_SESSION_KEY, "")):
        return None
    scope = _scope(user)
    if scope is None or (scope.tenant_id, scope.user_id) != (grant.tenant_id, grant.user_id):
        return None
    return Session(user, scope.tenant_id, scope.user_id, grant.expires_at)


def _hash_matches(user, stored) -> bool:
    """As django.contrib.auth.get_user: the current hash, or one made with a SECRET_KEY_FALLBACKS key."""
    if constant_time_compare(stored, user.get_session_auth_hash()):
        return True
    fallbacks = getattr(user, "get_session_auth_fallback_hash", None)
    return fallbacks is not None and any(constant_time_compare(stored, value) for value in fallbacks())


def revoke(session_key: str, notify: bool = True):
    """End every assistant credential issued from this cookie session."""
    grants = DelegationGrant.objects.using(_database()).filter(session_hash=_sha256(session_key))
    scopes = set(grants.values_list("tenant_id", "user_id"))
    grants.delete()
    if notify:
        for tenant_id, user_id in scopes:
            changes.notify_access_changed(tenant_id, user_id)


def prune_expired() -> int:
    """Call from a scheduled job to remove expired grants."""
    return DelegationGrant.objects.using(_database()).filter(expires_at__lte=timezone.now()).delete()[0]


@receiver(user_logged_out, dispatch_uid="tavrego_django.revoke_on_sign_out")
def _signed_out(sender, request, user, **kwargs):
    session = getattr(request, "session", None) if request is not None else None
    if session is not None and session.session_key:
        revoke(session.session_key)


__all__ = ["issue", "verify", "revoke", "prune_expired"]
