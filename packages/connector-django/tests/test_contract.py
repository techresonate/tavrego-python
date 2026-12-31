"""The language-neutral version 1 contract fixtures, run against the Django kit."""

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.http import Http404
from django.test import TestCase

from tavrego_django import Session, jsondata
from tavrego_django.actions import Registry
from tavrego_django.core import tavrego
from tavrego_django.models import Receipt
from tavrego_django.schema import SchemaError, accepts, compile_schema
from tests.contract_app.models import Project

PACKAGES = Path(__file__).resolve().parents[2]
FIXTURE_PATH = PACKAGES.parent / "contract-fixtures/contract.json"
if not FIXTURE_PATH.is_file():
    FIXTURE_PATH = PACKAGES / "connector/contract-fixtures/contract.json"
FIXTURES = json.loads(FIXTURE_PATH.read_text("utf-8"))
ROLES = {"editor": "e", "viewer": "v", "outsider": "o", "disabled": "d", "expired": "x"}
KEY = "k" * 64


class Vectors(TestCase):
    def test_canonical_json_matches_the_fixtures(self):
        for case in FIXTURES["canonical"]:
            value = jsondata.parse(json.dumps(case["value"]))
            self.assertEqual(jsondata.canonical(value), case["encoded"])

    def test_definition_fingerprints_match(self):
        for entry in FIXTURES["definitions"]:
            self.assertEqual(jsondata.fingerprint(entry["definition"]), entry["fingerprint"])

    def test_schema_results_match(self):
        for case in FIXTURES["schemas"]:
            schema = compile_schema(case["schema"])
            for item in case["values"]:
                self.assertEqual(accepts(schema, jsondata.parse(json.dumps(item["value"]))), item["accepted"], (case["schema"], item))

    def test_invalid_schemas_are_refused(self):
        for schema in FIXTURES["invalidSchemas"]:
            with self.assertRaises(SchemaError, msg=json.dumps(schema)[:120]):
                compile_schema(schema)

    def test_unit_is_display_only_on_numbers_and_refused_elsewhere(self):
        for raw in ({"type": "integer", "unit": "minutes"}, {"type": "number", "unit": "EUR"}):
            compiled = compile_schema(raw)
            self.assertTrue(accepts(compiled, 30))
            self.assertFalse(accepts(compiled, "30 minutes"))
        for invalid in (
            {"type": "string", "unit": "minutes"},
            {"type": "boolean", "unit": "minutes"},
            {"type": "number", "unit": ""},
            {"type": "number", "unit": " EUR"},
            {"type": "number", "unit": "a" * 21},
            {"type": "number", "unit": "min\n"},
            {"type": "number", "unit": "min\x7f"},
        ):
            with self.assertRaises(SchemaError, msg=json.dumps(invalid)):
                compile_schema(invalid)

    def test_json_parsing_matches_javascript(self):
        self.assertEqual(jsondata.parse("[1.0, 9007199254740993, 1e400]")[:2], [1, 9007199254740992.0])
        with self.assertRaises(ValueError):
            jsondata.parse("NaN")


class ContractTests(TestCase):
    can_edit = True
    record_visible = True

    def setUp(self):
        Project.objects.create(id="prj-apollo", name="Apollo", tenant="acme", revision=3)
        self.saved = (tavrego.registry, tavrego.session_resolver, tavrego.knowledge_resolver, tavrego.assistance)
        self.addCleanup(setattr, tavrego, "page_observation_resolver", tavrego.page_observation_resolver)
        tavrego.page_observation_resolver = None
        self.addCleanup(self.restore)
        tavrego.registry = Registry()
        tavrego.knowledge_resolver = None
        tavrego.assistance = None
        tavrego.resolve_session(self.resolve)
        tavrego.record_access = lambda user, ref: ref["type"] == "projects.read@1" and bool(self.project(user, ref["id"]))
        for entry in FIXTURES["definitions"][:2]:
            self.declare(entry["definition"])

    def test_manifest_emits_resolution_with_the_shared_fingerprint(self):
        entry = next(case for case in FIXTURES["definitions"] if "resolution" in case["definition"])
        self.declare(entry["definition"])
        manifest = self.connector("manifest").json()
        action = next(action for action in manifest["actions"] if action["version"] == "2")
        self.assertEqual(action["definition"], entry["definition"])
        self.assertEqual(action["fingerprint"], entry["fingerprint"])

    def restore(self):
        tavrego.registry, tavrego.session_resolver, tavrego.knowledge_resolver, tavrego.assistance = self.saved

    def resolve(self, token):
        role = next((name for name, char in ROLES.items() if token == char * 43), None)
        if role is None or role == "disabled":
            return None
        identity = "editor" if role == "expired" else role
        user = {"tenant": "globex" if identity == "outsider" else "acme", "can_edit": identity != "viewer" and self.can_edit}
        expires = datetime.now(timezone.utc) + (timedelta(minutes=-1) if role == "expired" else timedelta(minutes=1))
        return Session(user, user["tenant"], identity, expires)

    def project(self, user, project_id):
        if not self.record_visible:
            raise Http404
        found = Project.objects.filter(id=project_id, tenant=user["tenant"]).values("id", "name", "revision").first()
        if found is None:
            raise Http404
        return found

    def declare(self, definition):
        write = definition["effect"] != "read"
        action = (tavrego.action(definition["id"]).version(definition["version"]).description(definition["description"]).effect(definition["effect"])
                  .input(definition["inputSchema"]).output(definition["outputSchema"]).preconditions(definition["preconditionsSchema"])
                  .allowed(lambda user: not write or user["can_edit"])
                  .authorize(lambda user, data: bool(self.project(user, data["projectId"])))
                  .verify(lambda user, data, receipt: self.project(user, data["projectId"])))

        if "resolution" in definition:
            action.resolution(definition["resolution"])

        def preview(user, data):
            before = self.project(user, data["projectId"])
            return {"summary": f"Rename project “{before['name']}” to “{data['name']}”." if write else f"Read project “{before['name']}”.",
                    "before": before, "after": {**before, "name": data["name"], "revision": before["revision"] + 1} if write else before,
                    "preconditions": {"revision": before["revision"]}}

        def execute(user, data, operation):
            before = self.project(user, data["projectId"])
            if before["revision"] != operation.preconditions["revision"]:
                return {"outcome": "failed", "reason": "The project changed after the preview."}
            Project.objects.using(operation.using).filter(id=before["id"], tenant=user["tenant"]).update(
                name=data["name"], revision=before["revision"] + 1)
            if data["name"] == "crash":
                raise RuntimeError("Confidential write failure")
            if data["name"] == "rollback":
                return {"outcome": "failed", "reason": "The change could not be made."}
            return {"outcome": "succeeded", "output": self.project(user, data["projectId"])}

        action.preview(preview)
        if write:
            action.execute(execute)
        return action

    def connector(self, route, body=None, credential="Bearer " + "e" * 43):
        headers = {"HTTP_X_CONNECTOR_KEY": KEY}
        if credential:
            headers["HTTP_AUTHORIZATION"] = credential
        if body is None:
            return self.client.get(f"/api/tavrego/connector/{route}", **headers)
        return self.client.post(f"/api/tavrego/connector/{route}", data=json.dumps(body), content_type="application/json", **headers)

    def initial(self):
        return copy.deepcopy(next(case["body"] for case in FIXTURES["requests"] if case["title"] == "first delivery"))

    def test_same_requests_as_the_node_toolkit_produce_the_same_results_and_bindings(self):
        for case in FIXTURES["requests"]:
            credential = {"missing": "", "malformed": "Basic abc"}.get(case["credential"], "Bearer " + ROLES.get(case["credential"], "z") * 43)
            response = self.connector(case["route"], case.get("body"), credential)
            self.assertEqual(response.status_code, case["status"], case["title"])
            self.assertEqual(response["Cache-Control"], "no-store")
            if "reply" in case:
                reply = case["reply"]
                if case["route"] == "session":
                    # The expiry moves with the clock, so the shared fixture leaves it out.
                    reply = {**reply, "expiresAt": response.json()["expiresAt"]}
                    self.assertGreater(datetime.fromisoformat(reply["expiresAt"]), datetime.now(timezone.utc), case["title"])
                self.assertEqual(response.content.decode(), jsondata.canonical(jsondata.parse(json.dumps(reply))), case["title"])
            if case["route"] == "execute" and case["status"] == 200 and case["body"]["authorization"]["effect"] != "read":
                self.assertEqual(Receipt.objects.get(operation_id=case["body"]["operationId"]).binding, case["binding"], case["title"])
        self.assertTrue(Project.objects.filter(name="Apollo 2", revision=5).exists())
        self.assertEqual(Receipt.objects.count(), 3)

    def test_key_is_required_on_every_route(self):
        for key in ("", "x" * 64):
            response = self.client.get("/api/tavrego/connector/manifest", HTTP_X_CONNECTOR_KEY=key)
            self.assertEqual(response.status_code, 401)
        with self.settings(TAVREGO_CONNECTOR_KEY="short"):
            self.assertEqual(self.connector("manifest").status_code, 401)

    def test_strict_nested_envelopes_fail_before_dispatch(self):
        tampers = [lambda b: b["principal"].update(admin=True), lambda b: b["authorization"].update(extra=True),
                   lambda b: b["authorization"].update(policyRevision=-1), lambda b: b["authorization"].update(policyRevision="1"),
                   lambda b: b["preconditions"].update(revision="3"), lambda b: b.update(preconditions=[]),
                   lambda b: b["proposal"].update(input=[]), lambda b: b.update(connectorBinding=None)]
        for tamper in tampers:
            body = self.initial()
            tamper(body)
            self.assertEqual(self.connector("execute", body).status_code, 400)
        body = self.initial()
        body["authorization"]["execution"] = "browser"
        self.assertEqual(self.connector("execute", body).status_code, 403)
        self.assertEqual(Receipt.objects.count(), 0)

    def test_replays_reauthorize_and_optional_scope_fields_bind_the_receipt(self):
        body = self.initial()
        body["principal"]["installationId"] = "123e4567-e89b-42d3-a456-000000000001"
        body["connectorBinding"] = "connection-v1"
        self.assertEqual(self.connector("execute", body).status_code, 200)
        self.can_edit = False
        self.assertEqual(self.connector("execute", body).status_code, 403)
        self.assertEqual(self.connector("verify", body).status_code, 403)
        self.can_edit, self.record_visible = True, False
        self.assertEqual(self.connector("verify", body).status_code, 404)
        self.record_visible = True
        body["connectorBinding"] = "connection-v2"
        self.assertEqual(self.connector("execute", body).status_code, 409)
        self.assertEqual(self.connector("verify", body).json()["outcome"], "unknown")
        self.assertEqual(Project.objects.get().revision, 4)

    def test_an_output_of_the_wrong_shape_names_its_field_without_its_value(self):
        project = self.project
        self.project = lambda user, project_id: {**project(user, project_id), "name": ["Confidential"]}
        write = self.initial()
        read = {**write, "proposal": {"actionId": "projects.read", "actionVersion": "1", "input": {"projectId": "prj-apollo"}},
                "authorization": {**write["authorization"], "effect": "read", "approvalRequired": False,
                                  "fingerprint": FIXTURES["definitions"][0]["fingerprint"]}}
        with self.assertLogs("tavrego_connector", "ERROR") as logs:
            reply = self.connector("verify", read)
            self.assertEqual(reply.status_code, 200)  # Asking again would return the same shape.
            self.assertEqual((reply.json()["outcome"], reply.json()["problem"]), ("failed", {"rule": "type", "field": "/name"}))
            self.assertEqual(self.connector("execute", write).status_code, 503)
        self.assertEqual([record.getMessage() for record in logs.records], [
            f"projects.{name}@1 returned an output that does not match its outputSchema at /name (type)." for name in ("read", "rename")])
        self.assertNotIn("Confidential", reply.content.decode())
        self.assertEqual(Project.objects.get().revision, 3)
        self.assertEqual(Receipt.objects.count(), 0)

    def test_failed_and_interrupted_mutations_roll_back_record_changes(self):
        body = self.initial()
        body["proposal"]["input"]["name"] = "crash"
        with self.assertLogs("tavrego_django", "ERROR") as logs:
            self.assertEqual(self.connector("execute", body).status_code, 503)
        self.assertNotIn("Confidential", "".join(logs.output))
        self.assertEqual(self.connector("verify", body).json()["outcome"], "unknown")
        self.assertEqual(Receipt.objects.count(), 0)
        body["proposal"]["input"]["name"] = "rollback"
        self.assertEqual(self.connector("execute", body).status_code, 200)
        self.assertEqual(self.connector("verify", body).json()["outcome"], "failed")
        self.assertEqual(Receipt.objects.count(), 1)
        self.assertEqual(Project.objects.filter(name="Apollo", revision=3).count(), 1)

    def test_only_an_explicitly_eligible_write_accepts_an_owner_exception(self):
        definition = FIXTURES["definitions"][1]["definition"]
        (tavrego.action("projects.adjust").effect("reversible_mutation").approval("owner_policy")
         .input(definition["inputSchema"]).output({"type": "boolean"}).preconditions(definition["preconditionsSchema"])
         .authorize(lambda user, data: True).preview(lambda user, data: {})
         .execute(lambda user, data, operation: {"outcome": "succeeded", "output": True}).verify(lambda user, data, receipt: True))
        fingerprint = self.connector("manifest").json()["actions"][2]["fingerprint"]
        body = self.initial()
        body["proposal"]["actionId"] = "projects.adjust"
        body["authorization"]["fingerprint"] = fingerprint
        for approval in (False, True):
            body["operationId"] = f"123e4567-e89b-42d3-a456-00000000000{int(approval)}"
            body["authorization"]["approvalRequired"] = approval
            self.assertEqual(self.connector("execute", body).status_code, 200)
            self.assertEqual(self.connector("verify", body).json(), {"outcome": "succeeded", "output": True})

    def test_mutations_roll_back_if_the_outcome_cannot_fit_in_a_connector_response(self):
        definition = FIXTURES["definitions"][1]["definition"]

        def large(user, data, operation):
            Project.objects.using(operation.using).filter(id=data["projectId"]).update(revision=4)
            return {"outcome": "succeeded", "output": "a" * 65_534}
        (tavrego.action("projects.large").effect("reversible_mutation").input(definition["inputSchema"])
         .output({"type": "string"}).preconditions(definition["preconditionsSchema"]).authorize(lambda user, data: True)
         .preview(lambda user, data: {}).execute(large).verify(lambda user, data, receipt: ""))
        body = self.initial()
        body["proposal"]["actionId"] = "projects.large"
        body["authorization"]["fingerprint"] = self.connector("manifest").json()["actions"][2]["fingerprint"]
        with self.assertLogs("tavrego_django", "ERROR"):
            self.assertEqual(self.connector("execute", body).status_code, 503)
        self.assertEqual(self.connector("verify", body).json()["outcome"], "unknown")
        self.assertEqual(Receipt.objects.count(), 0)
        self.assertEqual(Project.objects.get().revision, 3)

    def test_a_preview_can_explain_a_refusal_in_plain_words(self):
        from tavrego_django import ConnectorError

        def refuse(user, data):
            raise ConnectorError(404, "That stage doesn't exist for this project.")
        definition = FIXTURES["definitions"][1]["definition"]
        tavrego.registry = Registry()
        builder = self.declare(definition)
        builder.preview(refuse)
        body = {"actionId": "projects.rename", "actionVersion": "1", "input": {"projectId": "prj-apollo", "name": "Next"}}
        response = self.connector("preflight", body)
        self.assertEqual((response.status_code, response.json()), (404, {"error": "That stage doesn't exist for this project."}))

    def test_invalid_declarations_are_refused(self):
        definition = FIXTURES["definitions"][0]["definition"]
        for change in ({"effect": "destructive_mutation", "approval": "owner_policy"}, {"effect": "read", "approval": "required"},
                       {"version": "bad version"}, {"timeout": 20}, {"label": " padded"}):
            tavrego.registry = Registry()
            builder = self.declare(definition)
            for name, value in change.items():
                getattr(builder, name)(value)
            with self.assertRaises(ValueError):
                tavrego.registry.actions()
        tavrego.registry = Registry()
        self.declare(definition)
        tavrego.registry.actions()
        with self.assertRaises(RuntimeError):
            tavrego.action("late.action")

    def test_assistance_manifest_and_knowledge_access_route(self):
        self.assertNotIn("assistance", self.connector("manifest").json())
        self.assertEqual(self.connector("knowledge-access", {"items": []}).status_code, 404)
        self.assertEqual(self.connector("knowledge-access").status_code, 404)

        with self.assertRaises(TypeError):
            tavrego.resolve_knowledge(None, assistance=True)
        tavrego.assistance = {"knowledge": True}
        self.assertNotIn("assistance", self.connector("manifest").json())

        tavrego.registry = Registry()
        tavrego.resolve_knowledge(
            lambda session: {
                "appVersion": "1",
                "manifestVersion": "1",
                "permissions": ["help.read"] if session.user["can_edit"] else [],
            },
            assistance=True,
        )
        manifest = self.connector("manifest").json()
        self.assertEqual(manifest["actions"], [])
        self.assertEqual(manifest["assistance"], {"knowledge": True})
        self.assertEqual(self.connector("capabilities").json(), [])
        items = [
            {"id": "faq", "kind": "source", "visibility": {"tenantIds": "all", "userIds": [], "permissions": ["help.read"]}},
            {"id": "other-tenant", "kind": "source", "visibility": {"tenantIds": ["other"], "userIds": [], "permissions": ["help.read"]}},
            {"id": "other-user", "kind": "source", "visibility": {"tenantIds": "all", "userIds": ["someone-else"], "permissions": ["help.read"]}},
            {"id": "admin-only", "kind": "source", "visibility": {"tenantIds": "all", "userIds": [], "permissions": ["admin"]}},
        ]
        editor_reply = self.connector("knowledge-access", {"items": items})
        self.assertEqual(editor_reply.status_code, 200)
        self.assertEqual(editor_reply.json()["allowed"], [{"id": "faq", "kind": "source"}])
        viewer_reply = self.connector("knowledge-access", {"items": items}, credential="Bearer " + "v" * 43)
        self.assertEqual(viewer_reply.status_code, 200)
        self.assertEqual(viewer_reply.json()["allowed"], [])
        self.assertEqual(self.connector("knowledge-access", {"items": [], "extra": True}).status_code, 400)

        # Fail closed when a callback returns malformed permissions or tries to pass allowed directly.
        tavrego.resolve_knowledge(lambda _session: {"appVersion": "1", "manifestVersion": "1", "permissions": "help.read"}, assistance=True)
        self.assertEqual(self.connector("knowledge-access", {"items": items}).status_code, 503)
        tavrego.resolve_knowledge(lambda _session: {"appVersion": "1", "manifestVersion": "1", "permissions": [], "allowed": [{"id": "faq", "kind": "source"}]}, assistance=True)
        self.assertEqual(self.connector("knowledge-access", {"items": items}).status_code, 503)


    def test_page_observation_uses_current_session_access_and_does_not_cache(self):
        page = {
            "appVersion": "1", "manifestVersion": "1", "pageId": "project", "selectionId": "prj-apollo",
            "capturedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "observation": {"revision": "12d06b6b-a90d-4720-9a0c-ff119cb85ff9",
                            "elements": [{"id": "edit-project", "state": "enabled"}]},
        }
        self.assertEqual(self.connector("page-observation", page).status_code, 404)
        self.assertEqual(self.connector("page-observation").status_code, 404)

        @tavrego.resolve_page_observation
        def resolve(session, claim):
            if not session.user["can_edit"] or not Project.objects.filter(
                    id=claim["selectionId"], tenant=session.tenant_id).exists():
                return None
            return {"title": "Project", "purpose": "Review this project.",
                    "elements": [{"id": "edit-project", "state": "enabled", "label": "Edit project"}]}

        missing_key = self.client.post("/api/tavrego/connector/page-observation", data="{", content_type="application/json")
        self.assertEqual(missing_key.status_code, 401)
        self.assertEqual(self.connector("page-observation").status_code, 405)
        editor = self.connector("page-observation", page)
        self.assertEqual(editor.status_code, 200)
        self.assertEqual(editor.headers["Cache-Control"], "no-store")
        self.assertEqual(editor.json()["elements"][0]["label"], "Edit project")
        for role in ("viewer", "outsider"):
            denied = self.connector("page-observation", page, "Bearer " + ROLES[role] * 43)
            self.assertEqual(denied.status_code, 200)
            self.assertIsNone(denied.json())
        self.can_edit = False
        self.assertIsNone(self.connector("page-observation", page).json())
        self.assertEqual(self.connector("page-observation", {**page, "capturedAt": "2000-01-01T00:00:00Z"}).status_code, 400)
        earlier = {**page, "capturedAt": "2000-01-01T00:00:00Z", "recheck": True}
        self.assertIsNone(self.connector("page-observation", earlier).json())
        self.can_edit = True
        self.assertEqual(self.connector("page-observation", earlier).json()["elements"][0]["label"], "Edit project")
        self.assertEqual(self.connector("page-observation", {**earlier, "recheck": False}).status_code, 400)
        self.assertEqual(self.connector("page-observation", page, "Bearer " + ROLES["expired"] * 43).status_code, 401)

        tavrego.resolve_page_observation(lambda _session, _claim: {
            "title": "Project", "purpose": "Review this project.", "elements": [], "email": "PRIVATE_CANARY",
        })
        invalid = self.connector("page-observation", page)
        self.assertEqual(invalid.status_code, 503)
        self.assertEqual(invalid.json(), {"error": "The request could not be completed."})
