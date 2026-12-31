# Tavrego Python connector

The shared version 1 protocol implements action declarations, schema and envelope validation,
authentication, per-request authorization, approval requirements, receipt binding, verification
and signed notifications. Django uses its existing ORM, migrations and cookie delegation.
The PostgreSQL integration uses synchronous psycopg 3 callbacks and bearer credentials.

Apply `tavrego_connector/migrations/0001_receipts.sql` once in the host database using your
migration tool. Retain receipts for the lifetime of possible retries. Use the same database for
host records and receipts. The connector requires a fresh idle autocommit connection per request,
either a psycopg connection context or a configured pool's connection context. Use the default
PostgreSQL READ COMMITTED isolation level. Never commit or close the connection inside a callback.

Resolve each bearer from backend state into a current, enabled `Session`. Use `connector.db` for
queries inside callbacks. Enforce tenant and record permissions on every read and write, and
check preconditions atomically in the write. Use `operation.using` (the same connection) for
the mutation. A returned failure rolls back the savepoint and records the failure. An exception
rolls back the entire operation. External systems must deduplicate on `operation.id`. Verification
must read current authorized state independently. Tavrego grants approval before dispatch. The
connector validates the required approval flag and binds the entire envelope to the receipt.

Set `base_url` to the installation URL for signed updates. A successful new write schedules a
notification after commit. For other changes, call `connector.notify_record_changed(tenant_id)`
or `connector.notify_access_changed(tenant_id, user_id)` after commit. Delivery is best effort.
Use a durable outbox if your application requires delivery across process restarts.

## Framework adapters

Install the extra for your framework. This is a beta. A version below `1.0` can need a change in
your code, so pin the exact version.

```sh
python -m pip install 'tavrego-connector[fastapi]==0.1.0b2'
python -m pip install 'tavrego-connector[flask]==0.1.0b2'
```

See the [integration guide](https://docs.tavrego.com/connect/python-connector/) for mounting.
Django installations need only the base package and the `tavrego-django` kit. Because the
installed Python package is imported as `tavrego_connector`, avoid naming a local application
module or Django app `tavrego_connector` (use a name such as `assistant`).

## Live page observation

Register `connector.resolve_page_observation(resolver)` to enable `POST /connector/page-observation`. The
callback receives the verified `Session` and a validated page dictionary. Check the
user’s current access to the requested page, selection and controls. Resolve
labels, states and any disabled reason from your application. Return `None`
when the page or selection is unavailable. Keep the reply limited to registered
controls the current session can see.

See the [page observation contract](https://docs.tavrego.com/reference/connector-api/#post-connectorpage-observation) for request and reply fields.

## Licence

MIT. Tavrego itself is a hosted service with its own terms.

## Earlier answers

Earlier answers stay as conversation history and are hidden only when access is
lost. Return current permitted data when verifying reads, omit forbidden fields,
and add one application-wide
[record access check](https://docs.tavrego.com/connect/receipts/#earlier-answers)
so Tavrego checks history access in one grouped call per request.
Test an update, then revoke access and check the earlier answer again.
