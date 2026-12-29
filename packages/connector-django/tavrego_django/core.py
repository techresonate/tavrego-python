from typing import Any, Callable, Optional

from tavrego_connector.core import ConnectorError, Operation, Receipt, Scope, Session, Tavrego as BaseTavrego, timestamp


class Tavrego(BaseTavrego):
    delegation_resolver = None

    def resolve_delegation(self, resolver: Callable[[Any], Optional[Scope]]):
        """Use Django's signed-in cookie session. The resolver maps the current, active Django user
        to its tenant and Tavrego user ID, or returns None to refuse."""
        from .delegation import verify

        self.delegation_resolver = resolver
        self.session_resolver = verify
        return resolver

    def notify_access_changed(self, tenant_id: str, user_id: Optional[str] = None, using: Optional[str] = None):
        """After the transaction commits: sign-out, account, role or permission change. Omit user_id
        when several people in the tenant are affected."""
        from . import changes

        changes.notify_access_changed(tenant_id, user_id, using=using)

    def notify_record_changed(self, tenant_id: str, using: Optional[str] = None):
        """After the transaction commits: records shown to this tenant were created, changed or deleted."""
        from . import changes

        changes.notify_record_changed(tenant_id, using=using)


tavrego = Tavrego()
