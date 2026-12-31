"""Dispatch version 1 connector requests."""

import json
import hashlib
import hmac
import logging
import re

from . import jsondata
from .core import ConnectorError, Operation, Receipt, Session, timestamp
from .page_observation import page_observation_facts, page_observation_request
from .schema import accepts, problem

log = logging.getLogger("tavrego_connector")

METHODS = {"manifest": "GET", "session": "GET", "capabilities": "GET", "preflight": "POST", "execute": "POST",
           "verify": "POST", "record-access": "POST", "change-check": "POST", "knowledge-access": "POST", "page-observation": "POST"}
OPTIONAL_RESOLVERS = {"knowledge-access": "knowledge_resolver", "page-observation": "page_observation_resolver"}


def endpoint_available(app, endpoint):
    resolver = OPTIONAL_RESOLVERS.get(endpoint)
    return endpoint in METHODS and (resolver is None or getattr(app, resolver, None) is not None)


KNOWLEDGE_KINDS = ("source", "workflow", "route", "target")
BEARER = re.compile(r"Bearer ([A-Za-z0-9_-]{32,256})")
ENVIRONMENTS = ("production", "staging", "development")


def _report(action, found):
    """Tell the developer which action and which field, never a value."""
    log.error("%s@%s returned an output that does not match its outputSchema at %s (%s).",
              action.definition["id"], action.definition["version"], found.get("field", "/"), found["rule"])


class MutationFailed(Exception):
    def __init__(self, result: dict):
        super().__init__("The mutation reported a failure.")
        self.result = result


def authorized(key, supplied):
    return isinstance(key, str) and len(key) >= 32 and hmac.compare_digest(
        hashlib.sha256(supplied.encode("utf-8", "surrogatepass")).digest(), hashlib.sha256(key.encode("utf-8")).digest())


def encode(body):
    encoded = jsondata.encode(body)
    if len(encoded) > jsondata.MAX_BYTES:
        raise ConnectorError(503)
    return encoded


def _body(raw):
    if len(raw) > jsondata.MAX_BYTES:
        raise ConnectorError(413)
    try:
        body = jsondata.parse(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ConnectorError(400) from None
    if not isinstance(body, dict):
        raise ConnectorError(400)
    return body


def _authorize(action, session, raw_input):
    if action.authorize(session.user, jsondata.copy(raw_input)) is not True:
        raise ConnectorError(403)


# ---------------------------------------------------------------- execution envelope


def _principal(value):
    if not jsondata.keys(value, ("appId", "tenantId", "userId"), ("installationId", "workflow")) \
            or not all(jsondata.valid_id(value[key]) for key in ("appId", "tenantId", "userId")):
        return False
    workflow = value.get("workflow")
    return ("installationId" not in value or jsondata.uuid(value["installationId"])) and (
        "workflow" not in value or (jsondata.keys(workflow, ("id", "revision")) and jsondata.uuid(workflow["id"])
                                    and jsondata.is_integer(workflow["revision"]) and 0 < workflow["revision"] <= jsondata.SAFE_INTEGER))


def _envelope(raw):
    authorization = raw.get("authorization")
    if (not jsondata.keys(raw, ("contractVersion", "operationId", "principal", "proposal", "preconditions", "approvalDigest",
                                "authorization"), ("connectorBinding",))
            or raw["contractVersion"] != "1" or not jsondata.uuid(raw["operationId"]) or not jsondata.hex64(raw["approvalDigest"])
            or ("connectorBinding" in raw and not jsondata.text(raw["connectorBinding"], 200))
            or not _principal(raw["principal"])
            or not jsondata.keys(authorization, ("effect", "approvalRequired", "fingerprint", "policyRevision"), ("execution",))
            or not jsondata.is_integer(authorization["policyRevision"])
            or not 0 <= authorization["policyRevision"] <= jsondata.SAFE_INTEGER):
        raise ConnectorError(400)
    return raw["operationId"].lower(), jsondata.fingerprint(raw)


def _check_scope(raw, session, app_id):
    if any(raw["principal"][key] != value for key, value in session.principal(app_id).items()):
        raise ConnectorError(403)


def _check_action(raw, action):
    authorization, approval = raw["authorization"], action.definition["approval"]
    if (authorization["effect"] != action.definition["effect"] or not jsondata.hex64(authorization["fingerprint"])
            or not hmac.compare_digest(action.fingerprint, authorization["fingerprint"])
            or type(authorization["approvalRequired"]) is not bool
            or (approval == "required" and not authorization["approvalRequired"])
            or (approval == "none" and authorization["approvalRequired"]) or "execution" in authorization):
        raise ConnectorError(403)
    if not accepts(action.definition["preconditionsSchema"], raw["preconditions"]):
        raise ConnectorError(400)


def _strings(value, minimum: int, maximum: int) -> bool:
    return isinstance(value, list) and minimum <= len(value) <= maximum and all(jsondata.text(item, 100) for item in value)


def _knowledge_access_request(body):
    if not jsondata.keys(body, ("items",)) or not isinstance(body["items"], list) or len(body["items"]) > 450:
        raise ConnectorError(400)
    for item in body["items"]:
        if (not jsondata.keys(item, ("id", "kind", "visibility")) or not jsondata.text(item["id"], 100)
                or item["kind"] not in KNOWLEDGE_KINDS):
            raise ConnectorError(400)
        visibility = item["visibility"]
        if (not jsondata.keys(visibility, ("tenantIds", "userIds", "permissions"))
                or not (visibility["tenantIds"] == "all" or _strings(visibility["tenantIds"], 1, 50))
                or not _strings(visibility["userIds"], 0, 50)
                or not _strings(visibility["permissions"], 0, 20)):
            raise ConnectorError(400)
    return jsondata.copy(body["items"])


def _knowledge_access_response(session: Session, items: list, config):
    if (not jsondata.keys(config, ("appVersion", "manifestVersion", "permissions"), ("routes", "targets"))
            or not jsondata.text(config["appVersion"], 100) or not jsondata.text(config["manifestVersion"], 100)
            or not isinstance(config["permissions"], list) or not all(jsondata.text(p, 100) for p in config["permissions"])
            or ("routes" in config and (not isinstance(config["routes"], list) or len(config["routes"]) > 100))
            or ("targets" in config and (not isinstance(config["targets"], list) or len(config["targets"]) > 200))
            or not jsondata.bounded(config)):
        raise RuntimeError("The knowledge callback returned an invalid reply.")
    granted = set(config["permissions"])
    allowed = [
        {"id": item["id"], "kind": item["kind"]}
        for item in items
        if (item["visibility"]["tenantIds"] == "all" or session.tenant_id in item["visibility"]["tenantIds"])
        and (not item["visibility"]["userIds"] or session.user_id in item["visibility"]["userIds"])
        and all(permission in granted for permission in item["visibility"]["permissions"])
    ]
    return {
        "appVersion": config["appVersion"],
        "manifestVersion": config["manifestVersion"],
        "allowed": allowed,
        "routes": list(config.get("routes", [])),
        "targets": list(config.get("targets", [])),
    }


class Protocol:
    """Shared dispatch. The host store supplies transactions, savepoints and durable receipts."""

    def __init__(self, app, app_id, environment, store, changes):
        self.app = app
        self.app_id = app_id
        self.environment = environment
        self.store = store
        self.changes = changes

    def dispatch(self, endpoint, method, credential, read_body):
        if not endpoint_available(self.app, endpoint):
            raise ConnectorError(404, "This route is unavailable.")
        if method != METHODS[endpoint]:
            raise ConnectorError(405)
        app_id, environment = self.app_id, self.environment
        if not jsondata.valid_id(app_id) or environment not in ENVIRONMENTS:
            raise ConnectorError(503)
        actions = self.app.registry.actions()
        if endpoint == "manifest":
            manifest = {"contractVersion": "1", "appId": app_id, "environment": environment, "actions": [
                {**action.reference(), "fingerprint": action.fingerprint, "definition": action.definition} for action in actions.values()]}
            if getattr(self.app, "assistance", None) and getattr(self.app, "knowledge_resolver", None) is not None:
                manifest["assistance"] = {"knowledge": True}
            if self.app.record_access:
                manifest["recordAccess"] = True
            return encode(manifest)
        body = _body(read_body()) if METHODS[endpoint] == "POST" else None
        if endpoint == "change-check":
            if not jsondata.keys(body, ("probeId",)) or not jsondata.uuid(body["probeId"]):
                raise ConnectorError(400)
            return encode({"ok": self.changes.check(body["probeId"])})
        session = self._session(credential)
        if endpoint == "session":
            return encode({**session.principal(app_id), "expiresAt": timestamp(session.expires_at)})
        if endpoint == "capabilities":
            return encode([action.reference() for action in actions.values() if action.allowed(session.user) is True])
        if endpoint == "knowledge-access":
            items = _knowledge_access_request(body)
            return encode(_knowledge_access_response(session, items, self.app.knowledge_resolver(session)))
        if endpoint == "page-observation":
            page = page_observation_request(body)
            reported = {element["id"]: element["state"] for element in page["observation"]["elements"]}
            return encode(page_observation_facts(self.app.page_observation_resolver(session, page), reported))
        if endpoint == "preflight":
            return encode(self._preview(session, body))
        if endpoint == "record-access":
            if not self.app.record_access:
                raise ConnectorError(404)
            if not jsondata.keys(body, ("records",)) or not isinstance(body["records"], list) or not 1 <= len(body["records"]) <= 64:
                raise ConnectorError(400)
            available = []
            for ref in body["records"]:
                if (not jsondata.keys(ref, ("type", "id", "fields")) or not jsondata.text(ref["type"], 200)
                        or not (jsondata.text(ref["id"], 200) or jsondata.is_integer(ref["id"]) and abs(ref["id"]) <= jsondata.SAFE_INTEGER)
                        or not isinstance(ref["fields"], list)
                        or not 1 <= len(ref["fields"]) <= 32 or not all(jsondata.text(k, 200) for k in ref["fields"])):
                    raise ConnectorError(400)
                action = actions.get(ref["type"])
                try:
                    schema = action.definition["outputSchema"] if action else {}
                    root = schema.get("properties", {})
                    records = root.get("kind", {}).get("const") == "records"
                    row = root["records"]["items"] if records else schema.get("items", schema)
                    props = row.get("properties", {})

                    def declared(key):
                        if not records or key == "title":
                            return key in props
                        label, fmt, unit = json.loads(key)
                        return (isinstance(json.loads(key), list) and jsondata.text(label, 200)
                                and accepts(props["fields"]["items"]["properties"]["label"], label)
                                and fmt in ("text", "date", "date-time", "number")
                                and (unit is None or jsondata.text(unit, 200)))
                    available.append(bool(action and action.is_read and action.allowed(session.user) is True
                                          and accepts(props["id"], ref["id"]) and all(declared(key) for key in ref["fields"])
                                          and self.app.record_access(session.user, ref) is True))
                except Exception:
                    available.append(False)
            if not session.valid():
                raise ConnectorError(401)
            return encode({"previousValues": available})
        return encode(self._operation(credential, session, app_id, body, endpoint))

    def _session(self, credential) -> Session:
        match = BEARER.fullmatch(credential)
        resolver = self.app.session_resolver
        session = resolver(match.group(1)) if match and resolver else None
        if not isinstance(session, Session) or not session.valid():
            raise ConnectorError(401)
        return session

    def _proposal(self, session, body):
        if not jsondata.keys(body, ("actionId", "actionVersion", "input")) or not jsondata.text(body["actionId"], 200) \
                or not jsondata.text(body["actionVersion"], 200):
            raise ConnectorError(400)
        action = self.app.registry.actions().get(f"{body['actionId']}@{body['actionVersion']}")
        if action is None or action.allowed(session.user) is not True:
            raise ConnectorError(403)
        if not accepts(action.definition["inputSchema"], body["input"]):
            raise ConnectorError(400)
        return action, jsondata.copy(body["input"])

    def _preview(self, session, body):
        action, arguments = self._proposal(session, body)
        _authorize(action, session, body["input"])
        preview = action.preview(session.user, arguments)
        if (not jsondata.keys(preview, ("summary", "before", "after", "preconditions")) or not jsondata.text(preview["summary"], 500)
                or not jsondata.bounded(preview["before"]) or not jsondata.bounded(preview["after"])
                or not accepts(action.definition["preconditionsSchema"], preview["preconditions"])):
            raise RuntimeError("The callback returned an invalid preview.")
        return preview

    def _operation(self, credential, session, app_id, raw, endpoint):
        operation_id, binding = _envelope(raw)
        _check_scope(raw, session, app_id)
        action, arguments = self._proposal(session, raw["proposal"])
        _check_action(raw, action)
        if action.is_read:
            _authorize(action, session, raw["proposal"]["input"])
            if endpoint == "execute":
                return {"accepted": True}
            output = action.verify(session.user, arguments, None)
            found = problem(action.definition["outputSchema"], output)
            if found:
                # Asking again returns the same shape, so this read ends here instead of being retried.
                _report(action, found)
                return {"outcome": "failed", "reason": "The application returned an output that does not match its schema.", "problem": found}
            return {"outcome": "succeeded", "output": output}

        def authorize() -> Session:
            # Waiters can outlive a permission change or sign-out while another worker holds the receipt.
            current = self._session(credential)
            _check_scope(raw, current, app_id)
            if action.allowed(current.user) is not True:
                raise ConnectorError(403)
            _authorize(action, current, raw["proposal"]["input"])
            return current

        if endpoint == "verify":
            return self._verify(operation_id, binding, action, arguments, authorize)
        self._execute(operation_id, binding, raw, action, arguments, authorize)
        return {"accepted": True}

    def _execute(self, operation_id, binding, raw, action, arguments, authorize):
        with self.store.transaction() as tx:
            # The unique operation ID serializes deliveries across workers. The reservation rolls back
            # with the mutation if anything interrupts the transaction.
            inserted = tx.reserve(operation_id, binding)
            session = authorize()
            if not inserted:
                saved = tx.find(operation_id)
                if saved is None:
                    raise ConnectorError(503)
                if not hmac.compare_digest(saved.binding, binding):
                    raise ConnectorError(409)
                if saved.result is None:
                    raise ConnectorError(503)
                return
            operation = Operation(operation_id, jsondata.copy(raw["preconditions"]), tx.using)
            succeeded = False
            try:
                with tx.savepoint():
                    result = action.execute(session.user, arguments, operation)
                    if (jsondata.keys(result, ("outcome", "reason")) and result["outcome"] == "failed"
                            and jsondata.text(result["reason"], 500)):
                        raise MutationFailed(result)
                    valid = jsondata.keys(result, ("outcome", "output")) and result["outcome"] == "succeeded"
                    found = problem(action.definition["outputSchema"], result["output"]) if valid else None
                    if found:
                        _report(action, found)
                    if not valid or found:
                        raise RuntimeError("The mutation returned an invalid outcome.")
                    encoded = jsondata.canonical(result)
                    if len(encoded.encode("utf-8")) > jsondata.MAX_BYTES:
                        raise RuntimeError("The mutation outcome exceeds the connector response limit.")
                succeeded = True
            except MutationFailed as failed:
                encoded = jsondata.canonical(failed.result)
            tx.save(operation_id, encoded)
            if succeeded:
                tx.notify_after_commit(session.tenant_id)

    def _verify(self, operation_id, binding, action, arguments, authorize):
        with self.store.transaction() as tx:
            session = authorize()
            saved = tx.find(operation_id)
            if saved is None or saved.result is None or not hmac.compare_digest(saved.binding, binding):
                return {"outcome": "unknown", "reason": "No receipt confirms this change."}
            result = jsondata.parse(saved.result)
            if result["outcome"] == "failed":
                return result
            observed = action.verify(session.user, arguments, Receipt(operation_id, jsondata.copy(result)))
            if accepts(action.definition["outputSchema"], observed) and jsondata.canonical(observed) == jsondata.canonical(result["output"]):
                return result
            return {"outcome": "unknown", "reason": "The record no longer matches the recorded change."}
