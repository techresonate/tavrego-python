# tavrego-django

Version 1 Tavrego connector kit for Django 4.2+ (Python 3.10+).

Your application supplies verified user sessions, current record permissions, previews and
the domain writes and read-backs. The package handles connector-key authentication, bearer
or delegated Django cookie sessions, strict envelope and schema checks, action fingerprints,
transactional single-execution receipts, fixed error responses and signed host change
notifications.

See the [Django guide](https://docs.tavrego.com/connect/django-connector/) for complete examples.

## Install

This is a beta. A version below `1.0` can need a change in your code, so pin the exact version.
It also installs `tavrego-connector`:

```sh
python -m pip install tavrego-django==0.1.0b2
```

Add `tavrego_django` to `INSTALLED_APPS`, run `python manage.py migrate`, include
`tavrego_django.urls` under your API prefix and declare actions in an existing app's
`tavrego.py` or a dedicated app such as `assistant`. Do not name a local Django app
`tavrego_connector` or `tavrego_django`: `tavrego_connector` is the Python kit package name
and a local app with that name shadows it.

| Setting | Required | Purpose |
| --- | --- | --- |
| `TAVREGO_APP_ID` | Yes | Backend application identifier. |
| `TAVREGO_ENVIRONMENT` | Yes | `production`, `staging` or `development`. |
| `TAVREGO_CONNECTOR_KEY` | Yes | Server-only connector key, at least 32 characters. |
| `TAVREGO_BASE_URL` | Strongly recommended | Installation base URL for signed change notifications. |
| `TAVREGO_ALLOWED_ORIGINS` | Cookie delegation | Exact origins allowed to request delegated credentials. |
| `TAVREGO_DELEGATION_LIFETIME` | Optional | 30–300 seconds, default 300. |
| `TAVREGO_DATABASE` | Optional | Database alias shared by receipts, grants and your action writes. |

Routes under the included prefix: `GET manifest`, `POST change-check` (key only),
`GET session`, `GET capabilities`, `POST preflight`, `POST execute`, `POST verify`
(key and bearer). All replies carry `Cache-Control: no-store`.

## Notifications

With `TAVREGO_BASE_URL` set, new successful connector mutations and delegated sign-outs
notify Tavrego after commit. Call `tavrego.notify_access_changed(tenant_id, user_id=None)`
and `tavrego.notify_record_changed(tenant_id)` for other committed changes. Delivery runs in
a four-thread background pool with up to three attempts that reuse one signed event ID.
Redirects are refused. A process exit can drop queued notifications; use an outbox when
every event must survive restarts.

## Live page observation

Register `tavrego.resolve_page_observation(resolver)` to enable `POST /connector/page-observation`. The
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
