from django.conf import settings
from django.db import transaction

from tavrego_connector import changes
from tavrego_connector.changes import destination, sign, valid_scope_id


def target():
    key = getattr(settings, "TAVREGO_CONNECTOR_KEY", "")
    found = destination(getattr(settings, "TAVREGO_BASE_URL", "") or "")
    return (key, *found) if key and found else None


def deliver(tenant_id, user_id=None):
    return changes.deliver(target(), tenant_id, user_id)


def check(probe_id):
    return changes.check(target(), probe_id)


def _enqueue(scope):
    changes.enqueue(target(), *scope)


def configured() -> bool:
    return target() is not None


def notify_access_changed(tenant_id: str, user_id=None, using=None):
    """After the current transaction commits: sign-out, account or permission change. Omit
    user_id when several people in the tenant are affected."""
    if configured() and valid_scope_id(tenant_id) and (user_id is None or valid_scope_id(user_id)):
        transaction.on_commit(lambda: _enqueue((tenant_id, user_id)), using=using or getattr(settings, "TAVREGO_DATABASE", "default"))


def notify_record_changed(tenant_id: str, using=None):
    """After the current transaction commits: lists and related reads in this tenant may differ."""
    notify_access_changed(tenant_id, None, using=using)
