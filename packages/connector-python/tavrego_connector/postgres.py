"""PostgreSQL-backed connector for synchronous application callbacks."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

import psycopg
from psycopg.rows import tuple_row

from . import changes, jsondata
from .core import ConnectorError, Tavrego
from .protocol import ENVIRONMENTS, METHODS, Protocol, authorized, encode, endpoint_available

log = logging.getLogger(__name__)


class Saved(NamedTuple):
    binding: str
    result: str | None


class Transaction:
    def __init__(self, db):
        self.using = db
        self.changed = None

    def savepoint(self):
        return self.using.transaction()

    def reserve(self, operation_id, binding):
        cursor = self.using.execute(
            "INSERT INTO tavrego_connector_receipts (operation_id, binding) VALUES (%s, %s) "
            "ON CONFLICT (operation_id) DO NOTHING", (operation_id, binding))
        return cursor.rowcount == 1

    def find(self, operation_id):
        with self.using.cursor(row_factory=tuple_row) as cursor:
            row = cursor.execute("SELECT binding, result FROM tavrego_connector_receipts WHERE operation_id = %s",
                                 (operation_id,)).fetchone()
        return Saved(*row) if row else None

    def save(self, operation_id, result):
        cursor = self.using.execute("UPDATE tavrego_connector_receipts SET result = %s WHERE operation_id = %s",
                                    (result, operation_id))
        if cursor.rowcount != 1:
            raise ConnectorError(503)

    def notify_after_commit(self, tenant_id):
        self.changed = tenant_id


def error(status, message=None):
    return status, encode({"error": message or ConnectorError(status).message})


class Connector(Tavrego):
    """One connector per installation. Provide a fresh autocommit psycopg connection context per request."""

    def __init__(self, *, app_id, connector_key, connect, environment="production", base_url=None):
        super().__init__()
        if not jsondata.valid_id(app_id) or environment not in ENVIRONMENTS:
            raise ValueError("Invalid application ID or environment.")
        if not isinstance(connector_key, str) or len(connector_key) < 32:
            raise ValueError("The connector key must contain at least 32 characters.")
        destination = changes.destination(base_url)
        if base_url is not None and not destination:
            raise ValueError("Invalid installation base URL.")
        self._target = (connector_key, *destination) if destination else None
        self._key = connector_key
        self._connect = connect
        self._db = ContextVar("tavrego_connection")
        self._protocol = Protocol(self, app_id, environment, self, self)

    @property
    def db(self) -> psycopg.Connection:
        """Current callback's connection. The write and receipt use this same transaction."""
        return self._db.get()

    @contextmanager
    def transaction(self):
        tx = Transaction(self.db)
        with self.db.transaction():
            yield tx
        if tx.changed is not None:
            self.notify_record_changed(tx.changed)

    def check(self, probe_id):
        return changes.check(self._target, probe_id)

    def notify_access_changed(self, tenant_id, user_id=None):
        """Call after an external permission or session change commits."""
        changes.enqueue(self._target, tenant_id, user_id)

    def notify_record_changed(self, tenant_id):
        """Call after an external record change commits."""
        changes.enqueue(self._target, tenant_id)

    def reject(self, key, endpoint, method):
        if not authorized(self._key, key):
            return error(401, "Unauthorized.")
        if not endpoint_available(self, endpoint):
            return error(404, "This route is unavailable.")
        if method != METHODS[endpoint]:
            return error(405)
        return None

    def handle(self, key, endpoint, method, credential, body):
        rejection = self.reject(key, endpoint, method)
        if rejection:
            return rejection
        try:
            if endpoint in ("manifest", "change-check"):
                return 200, self._protocol.dispatch(endpoint, method, credential, lambda: body)
            with self._connect() as db:
                if not db.autocommit or db.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                    raise ConnectorError(503)
                token = self._db.set(db)
                try:
                    return 200, self._protocol.dispatch(endpoint, method, credential, lambda: body)
                finally:
                    self._db.reset(token)
        except ConnectorError as exc:
            return error(exc.status, exc.message)
        except Exception as exc:
            log.error("Tavrego connector request failed (%s).", type(exc).__name__)
            return error(503)
