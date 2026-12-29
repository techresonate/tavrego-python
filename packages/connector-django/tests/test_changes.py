import hashlib
import hmac
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from django.test import TestCase, override_settings

from tavrego_django import changes
from tavrego_django.models import Receipt
from tests.test_contract import ContractTests

INSTALLATION = "db7afa0f-b06b-4252-8467-65b3dea18786"
EVENT = "0b8e0c9e-1f6a-4c55-9e4a-2a3f1a2b3c4d"
KEY = "k" * 64


class Receiver:
    """Stands in for Tavrego's /embed/{id}/changes endpoint and checks signatures like the runtime."""

    def __init__(self, statuses=(204,)):
        self.statuses, self.requests = list(statuses), []
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.requests.append((self.path, self.headers.get("X-Tavrego-Signature"), body))
                self.send_response(receiver.statuses.pop(0) if len(receiver.statuses) > 1 else receiver.statuses[0])
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/embed/{INSTALLATION}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def verified(self, index=0):
        path, signature, body = self.requests[index]
        payload = json.loads(body)
        message = (["tavrego.changes.check.v1", INSTALLATION, payload["timestamp"], payload["probeId"]] if "probeId" in payload else
                   ["tavrego.changes.v1", INSTALLATION, payload["timestamp"], payload["tenantId"], payload.get("userId"), payload["eventId"]])
        expected = hmac.new(KEY.encode(), json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()
        assert path == f"/embed/{INSTALLATION}/changes", path
        assert hmac.compare_digest(signature, expected)
        return payload


class SigningTests(TestCase):
    def test_signatures_match_the_node_kit(self):
        # Vectors computed with the Node.js connector (JSON.stringify + HMAC-SHA256).
        self.assertEqual(changes.sign(KEY, ["tavrego.changes.v1", INSTALLATION, 1790000000000, "department-3", "user-7", EVENT]),
                         "4e7e1b41d2c1af67beb362bf134776a207e498040abb676338679c311632f79b")
        self.assertEqual(changes.sign(KEY, ["tavrego.changes.v1", INSTALLATION, 1790000000000, "Département “Ü”  /x", None, EVENT]),
                         "88183c0e38e3904a612e5062885b09aa2e475a70be8fe02210b2358f8aa7d270")
        self.assertEqual(changes.sign(KEY, ["tavrego.changes.check.v1", INSTALLATION, 1790000000000, EVENT]),
                         "b453d917ccbe45be762251f184ce1cc8edc060efbb883747ae0f703fd92a4f5a")

    def test_only_https_or_loopback_installation_urls_are_used(self):
        self.assertEqual(changes.destination(f"https://tavrego.example/embed/{INSTALLATION}"),
                         (INSTALLATION, f"https://tavrego.example/embed/{INSTALLATION}/changes"))
        for url in (f"http://tavrego.example/embed/{INSTALLATION}", f"https://u:p@tavrego.example/embed/{INSTALLATION}",
                    f"https://tavrego.example/embed/{INSTALLATION}?x=1", "https://tavrego.example/embed/not-a-uuid", "", None):
            self.assertIsNone(changes.destination(url), url)

    def test_invalid_scopes_are_not_sent(self):
        for tenant in ("", "x" * 257, "a\nb", "\ud800"):
            self.assertFalse(changes.valid_scope_id(tenant))
        self.assertTrue(changes.valid_scope_id("x" * 256))


class DeliveryTests(TestCase):
    def serve(self, *statuses):
        self.receiver = Receiver(statuses)
        self.addCleanup(self.receiver.close)
        return override_settings(TAVREGO_BASE_URL=self.receiver.base_url)

    def test_retry_keeps_one_signed_event(self):
        with self.serve(503, 204):
            self.assertTrue(changes.deliver("acme", "editor"))
        first, second = self.receiver.requests
        self.assertEqual(first, second)
        self.assertEqual({k: self.receiver.verified()[k] for k in ("tenantId", "userId")}, {"tenantId": "acme", "userId": "editor"})

    def test_refusals_and_redirects_are_not_retried(self):
        for status in (403, 307):
            with self.serve(status):
                self.assertFalse(changes.deliver("acme"))
            self.assertEqual(len(self.receiver.requests), 1)
            self.assertEqual(set(self.receiver.verified()), {"tenantId", "timestamp", "eventId"})

    def test_unreachable_or_unconfigured_tavrego_fails_quietly(self):
        with override_settings(TAVREGO_BASE_URL=f"http://127.0.0.1:9/embed/{INSTALLATION}"):
            self.assertFalse(changes.deliver("acme"))
        self.assertFalse(changes.deliver("acme"))


class ConnectorChangeTests(ContractTests):
    """Connector routes: the key-only change check and notifications after committed mutations."""

    def check(self, body):
        return self.connector("change-check", body, credential="")

    def test_change_check_signs_only_a_valid_probe(self):
        probe = str(uuid.uuid4())
        for body in ({}, {"probeId": "x"}, {"probeId": probe, "url": "https://evil.example/"}):
            self.assertEqual(self.check(body).status_code, 400, body)
        self.assertEqual(self.check({"probeId": probe}).json(), {"ok": False})
        receiver = Receiver((204,))
        self.addCleanup(receiver.close)
        with override_settings(TAVREGO_BASE_URL=receiver.base_url):
            self.assertEqual(self.check({"probeId": probe}).json(), {"ok": True})
        self.assertEqual(receiver.verified()["probeId"], probe)

    @override_settings(TAVREGO_BASE_URL=f"https://tavrego.example/embed/{INSTALLATION}")
    def test_only_new_successful_mutations_notify_after_commit(self):
        sent = []
        with mock.patch.object(changes, "_enqueue", side_effect=sent.append):
            body = self.initial()
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.connector("execute", body).status_code, 200)
            self.assertEqual(sent, [("acme", None)])
            with self.captureOnCommitCallbacks(execute=True):
                self.connector("execute", body)
                self.connector("verify", body)
                failed = self.initial()
                failed["operationId"] = str(uuid.uuid4())
                self.connector("execute", failed)
                crash = self.initial()
                crash["operationId"] = str(uuid.uuid4())
                crash["proposal"]["input"]["name"] = "crash"
                crash["preconditions"]["revision"] = 4
                with self.assertLogs("tavrego_django", "ERROR"):
                    self.connector("execute", crash)
            self.assertEqual(sent, [("acme", None)], "replays, verification, failed and rolled-back writes send nothing")
            self.assertEqual(Receipt.objects.count(), 2)
