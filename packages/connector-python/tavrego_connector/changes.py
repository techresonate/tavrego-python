"""Signed host change notifications for Tavrego (scope only, never record contents).

Contract: POST {TAVREGO_BASE_URL}/changes with {tenantId, userId?, timestamp, eventId} and
X-Tavrego-Signature = hex HMAC-SHA256(connector key, JSON.stringify([
  "tavrego.changes.v1", installationId, timestamp, tenantId, userId ?? null, eventId])).
The setup check signs ["tavrego.changes.check.v1", installationId, timestamp, probeId] instead.

Notifications are queued only after the database transaction commits and are delivered from a
small background pool, so a slow or unavailable Tavrego never delays or fails a CRM request.
Delivery is best effort: a process exit can drop a queued notification (no outbox here).
"""

import hashlib
import hmac
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urlunsplit

log = logging.getLogger("tavrego_connector.changes")

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
LOOPBACK = {"localhost", "127.0.0.1", "[::1]"}
RETRY_DELAYS = (0, 0.1, 0.5)
TIMEOUT_SECONDS = 2
MAX_PENDING = 1000


def valid_scope_id(value) -> bool:
    # Tavrego accepts at most 256 UTF-16 code units without control characters or lone surrogates.
    return (isinstance(value, str) and value != "" and not re.search(r"[\u0000-\u001f\ud800-\udfff]", value)
            and len(value.encode("utf-16-be")) <= 512)


def js_json(value) -> bytes:
    """Compact JSON matching JavaScript JSON.stringify for the validated scalar values signed here."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sign(key: str, message: list) -> str:
    return hmac.new(key.encode("utf-8"), js_json(message), hashlib.sha256).hexdigest()


def destination(base_url):
    """(installationId, changes URL) from the widget's installation base URL, or None when unusable."""
    if not isinstance(base_url, str) or re.search(r"[?#\u0000- ]", base_url):
        return None
    try:
        parts = urlsplit(base_url)
        port = parts.port  # raises on an invalid port
    except ValueError:
        return None
    match = re.fullmatch(r"(.*/embed/)([0-9a-f-]+)/?", parts.path, re.IGNORECASE)
    host = parts.hostname or ""
    host = f"[{host}]" if ":" in host else host
    secure = parts.scheme == "https" or parts.scheme == "http" and host in LOOPBACK
    if not match or not UUID.fullmatch(match.group(2)) or parts.username or parts.password or not secure or not host:
        return None
    netloc = host + (f":{port}" if port else "")
    return match.group(2), urlunsplit((parts.scheme, netloc, match.group(1) + match.group(2) + "/changes", "", ""))


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirects)


def _post(url: str, signature: str, body: bytes) -> int:
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Tavrego-Signature": signature})
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


def deliver(found, tenant_id: str, user_id=None) -> bool:
    """Send one signed notification now. The envelope is frozen across retries so a lost
    acknowledgement cannot turn one committed change into several refreshes."""
    if not found or not valid_scope_id(tenant_id) or user_id is not None and not valid_scope_id(user_id):
        return False
    key, installation_id, url = found
    timestamp = int(time.time() * 1000)
    event_id = str(uuid.uuid4())
    payload = {"tenantId": tenant_id, "timestamp": timestamp, "eventId": event_id}
    if user_id is not None:
        payload["userId"] = user_id
    signature = sign(key, ["tavrego.changes.v1", installation_id, timestamp, tenant_id, user_id, event_id])
    body = js_json(payload)
    for wait in RETRY_DELAYS:
        if wait:
            time.sleep(wait)
        try:
            status = _post(url, signature, body)
        except (OSError, ValueError):
            continue
        if status == 204:
            return True
        if status < 500 and status not in (408, 429):
            break
    return False


def check(found, probe_id: str) -> bool:
    """Setup challenge from Tavrego: sign the probe and post it to the configured URL only."""
    if not found or not isinstance(probe_id, str) or not UUID.fullmatch(probe_id):
        return False
    key, installation_id, url = found
    timestamp = int(time.time() * 1000)
    signature = sign(key, ["tavrego.changes.check.v1", installation_id, timestamp, probe_id])
    try:
        return _post(url, signature, js_json({"timestamp": timestamp, "probeId": probe_id})) == 204
    except (OSError, ValueError):
        return False


# Coalesce identical scopes while they wait. A change committed while a delivery is in flight
# schedules another delivery, so the last committed state always produces a refresh.
_lock = threading.Lock()
_pending: set = set()
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tavrego-changes")


def _send(scope):
    with _lock:
        _pending.discard(scope)
    try:
        if not deliver(*scope):
            log.warning("Tavrego change notification could not be delivered.")
    except Exception:  # the change is already committed; never raise into the application
        log.warning("Tavrego change notification could not be delivered.")


def enqueue(target, tenant_id, user_id=None):
    if not target or not valid_scope_id(tenant_id) or user_id is not None and not valid_scope_id(user_id):
        return
    scope = (target, tenant_id, user_id)
    with _lock:
        if scope in _pending:
            return
        if len(_pending) >= MAX_PENDING:
            log.warning("The Tavrego change notification queue is full.")
            return
        _pending.add(scope)
    try:
        _pool.submit(_send, scope)
    except RuntimeError:
        with _lock:
            _pending.discard(scope)
        log.warning("The Tavrego change notification queue is unavailable.")
