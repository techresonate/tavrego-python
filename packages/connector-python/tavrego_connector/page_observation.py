"""Validate the version 1 browser claim before calling host authorization."""

import re
from datetime import datetime, timezone

from . import jsondata
from .core import ConnectorError

_CAPTURED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?Z")
_REVISION = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", re.ASCII | re.IGNORECASE)
_ELEMENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
_STATES = ("enabled", "disabled", "selected", "expanded", "collapsed")


def _acceptable_age(value, recheck):
    """A new report is at most 30 seconds old. Tavrego repeats the check for a page it already accepted."""
    if not isinstance(value, str) or not _CAPTURED_AT.fullmatch(value):
        return False
    iso = value[:-1]
    if "." in iso:  # Python 3.10 accepts microseconds in groups of three or six.
        seconds, fraction = iso.split(".", 1)
        iso = seconds + "." + fraction[:6].ljust(6, "0")
    try:
        time = datetime.fromisoformat(iso + "+00:00")
    except ValueError:
        return False
    age = (datetime.now(timezone.utc) - time).total_seconds()
    return age >= -5 and (recheck or age <= 30)


def page_observation_request(body):
    identifiers = ("appVersion", "manifestVersion", "pageId")
    if (not jsondata.keys(body, (*identifiers, "capturedAt", "observation"), ("selectionId", "recheck"))
            or not all(jsondata.text(body[key], 100) for key in identifiers)
            or ("selectionId" in body and not jsondata.text(body["selectionId"], 100))
            or ("recheck" in body and body["recheck"] is not True)
            or not _acceptable_age(body["capturedAt"], "recheck" in body)):
        raise ConnectorError(400)

    observation = body["observation"]
    if (not jsondata.keys(observation, ("revision", "elements"))
            or not isinstance(observation["revision"], str) or not _REVISION.fullmatch(observation["revision"])
            or not isinstance(observation["elements"], list) or len(observation["elements"]) > 16):
        raise ConnectorError(400)
    seen = set()
    for element in observation["elements"]:
        if (not jsondata.keys(element, ("id", "state")) or not isinstance(element["id"], str)
                or not _ELEMENT_ID.fullmatch(element["id"]) or element["id"] in seen or element["state"] not in _STATES):
            raise ConnectorError(400)
        seen.add(element["id"])
    return body


def _fact_text(value, limit):
    return jsondata.text(value, limit) and not re.search(r"[\x00-\x1f\x7f]", value)


def page_observation_facts(value, reported):
    if value is None:
        return None
    if (not jsondata.keys(value, ("title", "purpose", "elements"), ("problems",))
            or not isinstance(value.get("problems", []), list) or len(value.get("problems", [])) > 3
            or not all(_fact_text(reason, 240) for reason in value.get("problems", []))
            or not _fact_text(value["title"], 120) or not _fact_text(value["purpose"], 500)
            or not isinstance(value["elements"], list) or len(value["elements"]) > len(reported)):
        raise ConnectorError(503)

    seen = set()
    for element in value["elements"]:
        if (not jsondata.keys(element, ("id", "state", "label"), ("reason",))
                or not isinstance(element["id"], str) or element["id"] in seen or element["id"] not in reported
                or reported[element["id"]] != element["state"] or not _fact_text(element["label"], 120)
                or ("reason" in element and not _fact_text(element["reason"], 240))):
            raise ConnectorError(503)
        seen.add(element["id"])
    return value
