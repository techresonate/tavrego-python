import unittest


class ProtocolTests(unittest.TestCase):
    def test_knowledge_visibility_and_malformed_permissions(self):
        import json
        from datetime import datetime, timedelta, timezone
        from tavrego_connector.core import ConnectorError, Session, Tavrego
        from tavrego_connector.protocol import Protocol

        class _Noop:
            def check(self, _probe): return False

        app = Tavrego()
        app.resolve_session(lambda token: Session({"perm": token == "e" * 43}, "acme", "u1", datetime.now(timezone.utc) + timedelta(minutes=5)) if token in ("e" * 43, "v" * 43) else None)
        proto = Protocol(app, "help-py", "development", _Noop(), _Noop())

        # Unconfigured knowledge-access returns 404 for both GET and POST (never 405).
        for method in ("GET", "POST"):
            try:
                proto.dispatch("knowledge-access", method, "Bearer " + "e" * 43, lambda: b'{"items":[]}')
                raise AssertionError("expected 404")
            except ConnectorError as err:
                assert err.status == 404, (method, err.status)

        # Reject non-callable resolver and never emit assistance when resolver is None.
        try:
            app.resolve_knowledge(None, assistance=True)
            raise AssertionError("expected TypeError")
        except TypeError:
            pass
        app.assistance = {"knowledge": True}
        assert "assistance" not in json.loads(proto.dispatch("manifest", "GET", "", lambda: b""))

        app.resolve_knowledge(lambda s: {"appVersion": "1", "manifestVersion": "1", "permissions": ["help.read"] if s.user["perm"] else []}, assistance=True)
        manifest = json.loads(proto.dispatch("manifest", "GET", "", lambda: b""))
        assert manifest["assistance"] == {"knowledge": True} and manifest["actions"] == []

        items = [
            {"id": "ok", "kind": "source", "visibility": {"tenantIds": "all", "userIds": [], "permissions": ["help.read"]}},
            {"id": "other-tenant", "kind": "source", "visibility": {"tenantIds": ["other"], "userIds": [], "permissions": ["help.read"]}},
            {"id": "other-user", "kind": "source", "visibility": {"tenantIds": "all", "userIds": ["u2"], "permissions": ["help.read"]}},
            {"id": "admin", "kind": "source", "visibility": {"tenantIds": "all", "userIds": [], "permissions": ["admin"]}},
        ]
        payload = json.dumps({"items": items}).encode()
        res_e = json.loads(proto.dispatch("knowledge-access", "POST", "Bearer " + "e" * 43, lambda: payload))
        assert res_e["allowed"] == [{"id": "ok", "kind": "source"}], res_e
        res_v = json.loads(proto.dispatch("knowledge-access", "POST", "Bearer " + "v" * 43, lambda: payload))
        assert res_v["allowed"] == [], res_v

        # Fail closed when callback returns string permissions or tries to supply allowed.
        for bad in (
            {"appVersion": "1", "manifestVersion": "1", "permissions": "help.read"},
            {"appVersion": "1", "manifestVersion": "1", "permissions": [], "allowed": [{"id": "ok", "kind": "source"}]},
        ):
            app.resolve_knowledge(lambda _s, b=bad: b, assistance=True)
            try:
                proto.dispatch("knowledge-access", "POST", "Bearer " + "e" * 43, lambda: payload)
                raise AssertionError("expected RuntimeError")
            except RuntimeError:
                pass

    def test_page_observation_requires_verified_scope_and_fresh_data(self):
        import json
        from datetime import datetime, timedelta, timezone
        from tavrego_connector.core import ConnectorError, Session, Tavrego, timestamp
        from tavrego_connector.protocol import Protocol

        app = Tavrego()
        now = datetime.now(timezone.utc)
        app.resolve_session(lambda token: Session({}, "team-a", token[0], now + timedelta(minutes=1))
                            if token in ("e" * 43, "v" * 43) else None)
        protocol = Protocol(app, "example", "development", None, None)
        page = {"appVersion": "1", "manifestVersion": "1", "pageId": "settings", "capturedAt": timestamp(now),
                "selectionId": "owned", "observation": {"revision": "12d06b6b-a90d-4720-9a0c-ff119cb85ff9",
                "elements": [{"id": "2fa", "state": "enabled"}]}}

        def request(body=page, token="e", method="POST"):
            try:
                return 200, json.loads(protocol.dispatch("page-observation", method, "Bearer " + token * 43,
                                                          lambda: json.dumps(body).encode()))
            except ConnectorError as error:
                return error.status, None

        assert request() == (404, None)
        calls = []

        @app.resolve_page_observation
        def resolve(session, claim):
            calls.append((session.user_id, claim["selectionId"]))
            if session.user_id != "e" or claim["selectionId"] != "owned":
                return None
            return {"title": "Settings", "purpose": "Manage preferences.", "elements": []}

        assert request(method="GET")[0] == 405
        assert request(token="x")[0] == 401
        assert request({**page, "capturedAt": timestamp(now - timedelta(seconds=31))})[0] == 400
        assert request({**page, "capturedAt": timestamp(now + timedelta(seconds=6))})[0] == 400
        assert request({**page, "recheck": True, "capturedAt": timestamp(now + timedelta(seconds=6))})[0] == 400
        for bad_flag in (False, None, 1, "true"):
            assert request({**page, "recheck": bad_flag})[0] == 400
        assert request({**page, "text": "raw DOM"})[0] == 400
        assert request({**page, "observation": {**page["observation"], "elements": page["observation"]["elements"] * 2}})[0] == 400
        assert not calls
        assert request()[1]["title"] == "Settings"
        assert request(token="v") == (200, None)
        assert request({**page, "selectionId": "other-tenant"}) == (200, None)
        assert calls == [("e", "owned"), ("v", "owned"), ("e", "other-tenant")]
        # A repeated check names an older report. Every other check, and the access decision, stay the same.
        earlier = {**page, "recheck": True, "capturedAt": timestamp(now - timedelta(minutes=5))}
        assert request(earlier)[1]["title"] == "Settings"
        assert request(earlier, token="v") == (200, None)
        assert request({**earlier, "text": "raw DOM"})[0] == 400
        valid = {"title": "Settings", "purpose": "Manage preferences.", "elements": [{"id": "2fa", "state": "enabled", "label": "Security"}]}
        app.resolve_page_observation(lambda _s, _p: valid)
        assert request() == (200, valid)
        for bad in (
            {**valid, "email": "PRIVATE_CANARY"},
            {**valid, "purpose": "a" * 501},
            {**valid, "elements": [{"id": "unreported", "state": "enabled", "label": "Unreported"}]},
            {**valid, "elements": [{**valid["elements"][0], "state": "disabled"}]},
            {**valid, "elements": valid["elements"] * 2},
        ):
            def resolve_malformed(_session, claim, result=bad):
                claim["observation"]["elements"].append({"id": "unreported", "state": "enabled"})
                return result
            app.resolve_page_observation(resolve_malformed)
            assert request() == (503, None)


class HistoryTests(unittest.TestCase):
    def test_shared_access_vectors_and_role_change(self):
        import json
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from tavrego_connector.core import ConnectorError, Session, Tavrego
        from tavrego_connector.protocol import Protocol

        packages = Path(__file__).resolve().parents[2]
        path = packages.parent / "contract-fixtures/contract.json"
        if not path.exists():
            path = packages / "connector/contract-fixtures/contract.json"
        fixture = json.loads(path.read_text(encoding="utf-8"))
        definition = next(item["definition"] for item in fixture["definitions"] if item["definition"]["id"] == "projects.read")
        owner = {"tenant": "acme", "role": "manager"}
        other = {"tenant": "globex", "role": "manager"}
        project = {"id": "prj-apollo", "name": "Apollo 2", "revision": 5}
        app = Tavrego()

        def resolve(token):
            user, identity = (owner, "editor") if token == "e" * 43 else (other, "outsider")
            return Session(user, user["tenant"], identity, datetime.now(timezone.utc) + timedelta(minutes=1))

        app.resolve_session(resolve)
        (app.action(definition["id"]).version(definition["version"]).description(definition["description"])
            .effect("read").input(definition["inputSchema"]).output(definition["outputSchema"])
            .preconditions(definition["preconditionsSchema"])
            .authorize(lambda user, data: user["tenant"] == "acme" and data["projectId"] == project["id"])
            .preview(lambda user, data: {})
            .verify(lambda user, data, receipt: dict(project)))
        app.record_access = lambda user, ref: (user["role"] == "manager" and user["tenant"] == "acme"
                                               and ref["type"] == "projects.read@1" and ref["id"] == project["id"])
        protocol = Protocol(app, "northwind", "production", None, None)

        def send(case):
            token = "o" if case["credential"] == "outsider" else "e"
            return json.loads(protocol.dispatch(case["route"], "POST", "Bearer " + token * 43,
                                                lambda: json.dumps(case["body"]).encode()))

        cases = [case for case in fixture["requests"] if case["title"] in ("read execute", "read verifies current data")
                 or case["route"] == "record-access"]
        for case in cases:
            if case["status"] == 200:
                self.assertEqual(send(case), case["reply"], case["title"])
            else:
                with self.assertRaises(ConnectorError) as denied:
                    send(case)
                self.assertEqual(denied.exception.status, case["status"])
        proof = next(case for case in cases if case["route"] == "record-access")
        project.update(name="Updated", revision=6)
        self.assertEqual(send(proof), {"previousValues": [True]})
        owner["role"] = "member"
        self.assertEqual(send(proof), {"previousValues": [False]})
