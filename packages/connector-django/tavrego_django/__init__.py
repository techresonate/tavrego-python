"""Version 1 Tavrego connector kit for Django.

Declare actions and session resolution in an installed app's ``tavrego.py``::

    from tavrego_django import tavrego, Scope, object_schema
"""

import importlib
import importlib.util
from typing import Optional

from django.core.exceptions import ImproperlyConfigured


def _clash_error(location: Optional[str] = None) -> ImproperlyConfigured:
    where = f" ({location})" if location else ""
    return ImproperlyConfigured(
        f"Cannot start tavrego_django: a local package or Django app named 'tavrego_connector'{where} "
        "clashes with the installed 'tavrego-connector' Python kit package. "
        "Rename your local app (for example to 'assistant') and update INSTALLED_APPS, imports and URLs."
    )


def _connector_location(spec) -> Optional[str]:
    if spec.origin and spec.origin != "namespace":
        return spec.origin
    locations = spec.submodule_search_locations
    return next(iter(locations), None) if locations else None


def _ensure_connector_package() -> None:
    spec = importlib.util.find_spec("tavrego_connector")
    if spec is None:
        return
    location = _connector_location(spec)
    if spec.submodule_search_locations is None:
        raise _clash_error(location)
    try:
        core = importlib.import_module("tavrego_connector.core")
        protocol = importlib.import_module("tavrego_connector.protocol")
    except ModuleNotFoundError as exc:
        if exc.name in ("tavrego_connector", "tavrego_connector.core", "tavrego_connector.protocol"):
            raise _clash_error(location) from None
        raise
    if not (hasattr(core, "Tavrego") and hasattr(core, "ConnectorError") and hasattr(protocol, "Protocol")):
        raise _clash_error(location)


_ensure_connector_package()

from .core import ConnectorError, Operation, Receipt, Scope, Session, tavrego  # noqa: E402
from .schema import object_schema  # noqa: E402

__all__ = ["tavrego", "Session", "Scope", "Operation", "Receipt", "ConnectorError", "object_schema"]
