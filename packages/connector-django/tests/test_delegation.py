import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from tavrego_django import Scope, changes
from tavrego_django.core import tavrego
from tavrego_django.models import DelegationGrant

ORIGIN = "https://app.example"
KEY = "k" * 64


class DelegationTests(TestCase):
    tenant = "acme"

    def setUp(self):
        self.saved = (tavrego.session_resolver, tavrego.delegation_resolver)
        self.addCleanup(lambda: setattr(tavrego, "session_resolver", self.saved[0]) or setattr(tavrego, "delegation_resolver", self.saved[1]))
        tavrego.resolve_delegation(lambda user: Scope(self.tenant, f"user-{user.pk}") if user.username != "blocked" else None)
        self.sam = User.objects.create_user("sam", password="pw-sam-123456")
        self.sent = []
        patcher = mock.patch.object(changes, "_enqueue", side_effect=self.sent.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, client=None, origin=ORIGIN):
        client = client or self.client
        return client.post("/tavrego/delegation", data="{}", content_type="application/json", HTTP_ORIGIN=origin)

    def bearer(self):
        self.client.force_login(self.sam)
        response = self.issue()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        return "Bearer " + response.json()["token"]

    def session(self, bearer):
        return self.client.get("/api/tavrego/connector/session", HTTP_X_CONNECTOR_KEY=KEY, HTTP_AUTHORIZATION=bearer)

    def test_a_signed_in_user_gets_a_scoped_short_lived_bearer(self):
        bearer = self.bearer()
        reply = self.session(bearer).json()
        self.assertEqual({k: reply[k] for k in ("appId", "tenantId", "userId")}, {"appId": "northwind", "tenantId": "acme", "userId": f"user-{self.sam.pk}"})
        grant = DelegationGrant.objects.get()
        self.assertNotIn(bearer[7:], grant.token_hash)
        self.assertNotIn(self.client.session.session_key, grant.encrypted_session)

    def test_origin_csrf_and_sign_in_are_required(self):
        self.client.force_login(self.sam)
        self.assertEqual(self.issue(origin="https://evil.example").status_code, 403)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.sam)
        self.assertEqual(self.issue(strict).status_code, 403)
        self.assertEqual(self.issue(Client()).status_code, 401)
        self.assertEqual(self.client.get("/tavrego/delegation", HTTP_ORIGIN=ORIGIN).status_code, 405)
        blocked = User.objects.create_user("blocked", password="pw-blocked-1234")
        self.client.force_login(blocked)
        self.assertEqual(self.issue().status_code, 401)
        self.assertEqual(DelegationGrant.objects.count(), 0)

    @override_settings(TAVREGO_BASE_URL="https://tavrego.example/embed/db7afa0f-b06b-4252-8467-65b3dea18786")
    def test_sign_out_revokes_and_notifies(self):
        bearer = self.bearer()
        self.sent.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.logout()
        self.assertEqual(self.session(bearer).status_code, 401)
        self.assertEqual(self.sent, [("acme", f"user-{self.sam.pk}")])
        self.assertEqual(DelegationGrant.objects.count(), 0)

    def test_password_change_deactivation_and_scope_change_end_access(self):
        bearer = self.bearer()
        self.sam.set_password("pw-sam-changed-654321")
        self.sam.save()
        self.assertEqual(self.session(bearer).status_code, 401)
        bearer = self.bearer()
        self.sam.is_active = False
        self.sam.save()
        self.assertEqual(self.session(bearer).status_code, 401)
        self.sam.is_active = True
        self.sam.save()
        bearer = self.bearer()
        self.tenant = "globex"
        self.assertEqual(self.session(bearer).status_code, 401)

    def test_tampered_or_rotated_secrets(self):
        bearer = self.bearer()
        with override_settings(SECRET_KEY="rotated-" + "y" * 50, SECRET_KEY_FALLBACKS=["tavrego-django-tests-only-" + "x" * 40]):
            self.assertEqual(self.session(bearer).status_code, 200)
        with override_settings(SECRET_KEY="other-" + "z" * 50):
            self.assertEqual(self.session(bearer).status_code, 401)
        grant = DelegationGrant.objects.get()
        grant.encrypted_session = grant.encrypted_session[:-4] + "AAAA"
        grant.save()
        self.assertEqual(self.session(bearer).status_code, 401)

    def test_signed_cookie_sessions_are_refused(self):
        self.client.force_login(self.sam)
        with override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies"):
            self.assertEqual(self.issue().status_code, 503)
