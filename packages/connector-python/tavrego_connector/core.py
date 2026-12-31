"""Public types and per-application registry."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from . import jsondata
from .actions import ActionBuilder, Registry

MESSAGES = {400: "Check the request and try again.", 401: "Sign in again.", 403: "This request is not permitted.",
            404: "This record is not available.", 405: "Method not allowed.", 409: "This operation describes a different change.",
            413: "The request is too large."}


class ConnectorError(Exception):
    """Ends a connector request with a public message. Other exception messages stay private.

    A preview may pass a short, plain correction, for example
    ``ConnectorError(404, "That stage doesn't exist for this deal's department.")``. Tavrego shows
    the model only short plain sentences on preflight 400, 404 and 409 replies and drops the rest,
    so never put record names, identifiers or internal details in it.
    """

    def __init__(self, status: int, message: Optional[str] = None):
        super().__init__("The connector rejected the request.")
        self.status = status if status in (400, 401, 403, 404, 405, 409, 413, 503) else 503
        self.public = message if isinstance(message, str) and 0 < len(message) <= 240 and "\n" not in message else None

    @property
    def message(self) -> str:
        return self.public or MESSAGES.get(self.status, "The request could not be completed.")


@dataclass(frozen=True)
class Session:
    """The current application user behind a credential, from verified backend state."""

    user: Any
    tenant_id: str
    user_id: str
    expires_at: datetime

    def valid(self) -> bool:
        expires = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=timezone.utc)
        return jsondata.valid_id(self.tenant_id) and jsondata.valid_id(self.user_id) and expires > datetime.now(timezone.utc)

    def principal(self, app_id: str) -> dict:
        return {"appId": app_id, "tenantId": self.tenant_id, "userId": self.user_id}


@dataclass(frozen=True)
class Scope:
    """Returned by a delegation resolver: the user's current tenant and Tavrego user ID."""

    tenant_id: str
    user_id: str


@dataclass(frozen=True)
class Operation:
    """Passed to execute(): the operation ID, validated preconditions and the receipt database alias or connection.
    Systems called from execute() must deduplicate by `id`."""

    id: str
    preconditions: dict
    using: Any


@dataclass(frozen=True)
class Receipt:
    operation_id: str
    result: dict


def timestamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Tavrego:
    """Declare actions and resolve sessions, usually from an app's tavrego.py module."""

    def __init__(self):
        self.record_access = None
        self.registry = Registry()
        self.session_resolver: Optional[Callable[[str], Optional[Session]]] = None
        self.page_observation_resolver: Optional[Callable[[Session, dict], Optional[dict]]] = None
        self.knowledge_resolver: Optional[Callable[[Session], dict]] = None
        self.assistance: Optional[dict] = None

    def action(self, action_id: str) -> ActionBuilder:
        return self.registry.action(action_id)

    def resolve_session(self, resolver: Callable[[str], Optional[Session]]):
        """Map an opaque bearer token to the current enabled user, tenant and expiry, or None."""
        self.session_resolver = resolver
        return resolver

    def resolve_knowledge(self, resolver: Callable[[Session], dict], *, assistance: bool = False):
        """Supply appVersion, manifestVersion, permissions (and optional routes/targets) for POST /connector/knowledge-access.

        The connector kit itself enforces tenantIds, userIds and permissions on every requested item.
        Pass assistance=True to declare assistance.knowledge in the manifest.
        """
        if not callable(resolver):
            raise TypeError("resolve_knowledge requires a callable resolver.")
        if type(assistance) is not bool:
            raise TypeError("assistance must be a boolean.")
        self.knowledge_resolver = resolver
        self.assistance = {"knowledge": True} if assistance else None
        return resolver

    def resolve_page_observation(self, resolver: Callable[[Session, dict], Optional[dict]]):
        """Supply current, permitted page facts for the verified session, or None."""
        if not callable(resolver):
            raise TypeError("resolve_page_observation requires a callable resolver.")
        self.page_observation_resolver = resolver
        return resolver
