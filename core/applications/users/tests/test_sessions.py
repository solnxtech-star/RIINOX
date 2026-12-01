"""Server-side sign-in sessions (users.sessions): login, immediate logout, idle expiry, rotation,
the two-tab grace window, stolen-token reuse, device list, and what the store keeps."""

from __future__ import annotations

from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.test import override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from core.applications.users.models import User
from core.applications.users.session_tokens import SESSION_CLAIM
from core.applications.users.session_tokens import SessionAccessToken
from core.applications.users.sessions import _key
from core.applications.users.sessions import _seen_key

PASSWORD = "Pa55-word-long!"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SessionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email="ada@shop.ng", password=PASSWORD, is_verified=True, name="Ada")
        self.client = APIClient()

    # helpers ------------------------------------------------------------- #
    def _login(self, agent="Chrome on Windows"):
        response = self.client.post(
            "/api/auth/jwt/login/", {"email": "ada@shop.ng", "password": PASSWORD}, format="json",
            headers={"user-agent": agent}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _me(self, access):
        return APIClient().get("/api/users/me/", HTTP_AUTHORIZATION=f"Bearer {access}")

    def _refresh(self, refresh):
        return self.client.post("/api/auth/jwt/refresh/", {"refresh": refresh}, format="json")

    def _sid(self, access):
        return SessionAccessToken(access)[SESSION_CLAIM]

    # signing in and out -------------------------------------------------- #
    def test_login_opens_a_session_that_requests_use(self):
        tokens = self._login()
        self.assertEqual(self._me(tokens["access"]).status_code, 200)
        devices = APIClient()
        devices.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        listed = devices.get("/api/users/sessions/").json()
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["current"])
        self.assertEqual(listed[0]["user_agent"], "Chrome on Windows")

    def test_logout_ends_the_session_at_once_even_the_access_token(self):
        tokens = self._login()
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        self.assertEqual(client.post("/api/users/logout/", {}, format="json").status_code, 204)
        response = self._me(tokens["access"])
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "SESSION_ENDED")
        self.assertEqual(self._refresh(tokens["refresh"]).status_code, 401)

    def test_idle_session_ends(self):
        tokens = self._login()
        cache.delete(_seen_key(self._sid(tokens["access"])))  # what 20 idle minutes do in Redis
        self.assertEqual(self._me(tokens["access"]).status_code, 401)
        self.assertEqual(self._refresh(tokens["refresh"]).status_code, 401)

    def test_tokens_from_before_sessions_are_refused(self):
        legacy = str(AccessToken.for_user(self.user))
        self.assertEqual(self._me(legacy).status_code, 401)

    # rotation, grace and theft ------------------------------------------- #
    def test_refresh_rotates_and_the_new_pair_works(self):
        tokens = self._login()
        renewed = self._refresh(tokens["refresh"]).json()
        self.assertNotEqual(renewed["refresh"], tokens["refresh"])
        self.assertEqual(self._sid(renewed["access"]), self._sid(tokens["access"]))  # same session
        self.assertEqual(self._me(renewed["access"]).status_code, 200)
        self.assertEqual(self._refresh(renewed["refresh"]).status_code, 200)

    def test_a_replayed_old_refresh_token_ends_the_session_and_emails_the_user(self):
        tokens = self._login()
        renewed = self._refresh(tokens["refresh"]).json()
        sid = self._sid(tokens["access"])
        record = cache.get(_key(sid))
        record["rotated_at"] -= 31  # past the two-tab grace window
        cache.set(_key(sid), record, 3600)

        with self.captureOnCommitCallbacks(execute=True):
            replay = self._refresh(tokens["refresh"])
        self.assertEqual(replay.status_code, 401)
        self.assertEqual(replay.json()["code"], "SESSION_REVOKED")
        # The thief's copy and the real user's current tokens both stop working.
        self.assertEqual(self._me(renewed["access"]).status_code, 401)
        self.assertEqual(self._refresh(renewed["refresh"]).status_code, 401)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["ada@shop.ng"])

    def test_store_keeps_fingerprints_not_tokens(self):
        tokens = self._login()
        record = cache.get(_key(self._sid(tokens["access"])))
        self.assertNotIn(tokens["refresh"], str(record))
        renewed = self._refresh(tokens["refresh"]).json()
        record = cache.get(_key(self._sid(tokens["access"])))
        self.assertNotIn(renewed["refresh"], str(record))  # the grace copy is encrypted

    # devices ------------------------------------------------------------- #
    def test_sign_one_device_out_and_log_out_everywhere(self):
        laptop = self._login("Laptop")
        phone = self._login("Phone")
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {laptop['access']}")
        self.assertEqual(len(client.get("/api/users/sessions/").json()), 2)

        self.assertEqual(client.delete(f"/api/users/sessions/{self._sid(phone['access'])}/").status_code, 204)
        self.assertEqual(self._me(phone["access"]).status_code, 401)
        self.assertEqual(self._me(laptop["access"]).status_code, 200)
        self.assertEqual(client.delete("/api/users/sessions/notmysession123/").status_code, 404)

        tablet = self._login("Tablet")
        self.assertEqual(client.post("/api/users/logout/", {"all": True}, format="json").status_code, 204)
        for device in (laptop, tablet):
            self.assertEqual(self._me(device["access"]).status_code, 401)

    def test_verify_checks_the_session(self):
        tokens = self._login()
        self.assertEqual(self.client.post("/api/auth/jwt/verify/", {"token": tokens["access"]}).status_code, 200)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        client.post("/api/users/logout/", {}, format="json")
        self.assertEqual(self.client.post("/api/auth/jwt/verify/", {"token": tokens["access"]}).status_code, 401)

    def test_deactivated_user_cannot_refresh(self):
        tokens = self._login()
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(self._refresh(tokens["refresh"]).status_code, 401)

    def test_no_never_expiring_tokens_bypass_sessions(self):
        # The old DRF token login is gone ...
        response = self.client.post("/api/auth-token/", {"username": "ada@shop.ng", "password": PASSWORD})
        self.assertEqual(response.status_code, 404)
        # ... and a DRF token, if one still exists in the database, signs nobody in.
        from rest_framework.authtoken.models import Token

        token = Token.objects.create(user=self.user)
        response = APIClient().get("/api/users/me/", HTTP_AUTHORIZATION=f"Token {token.key}")
        self.assertEqual(response.status_code, 401)



class SessionStoreSizeTests(TestCase):
    """Ended sessions must not linger in Redis (memory), while live ones behave exactly as before."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email="ada@shop.ng", password=PASSWORD, is_verified=True, name="Ada")
        self.client = APIClient()

    def _login(self, agent="Chrome on Windows"):
        response = self.client.post(
            "/api/auth/jwt/login/", {"email": "ada@shop.ng", "password": PASSWORD}, format="json",
            headers={"user-agent": agent},
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _refresh(self, refresh):
        return self.client.post("/api/auth/jwt/refresh/", {"refresh": refresh}, format="json")

    def _sid(self, access):
        return SessionAccessToken(access)[SESSION_CLAIM]

    def test_record_is_kept_only_a_little_longer_than_activity(self):
        import time

        from core.applications.users.sessions import _idle
        from core.applications.users.sessions import _record_ttl
        from core.applications.users.sessions import _touch_every

        thirty_days = time.time() + 30 * 86400
        self.assertLessEqual(_record_ttl(thirty_days), _idle() + _touch_every() + 60)
        self.assertLessEqual(_record_ttl(time.time() + 120), 120)  # never past the session's end

    def test_two_tab_grace_pair_lives_in_its_own_short_key(self):
        from core.applications.users.sessions import _grace_key

        tokens = self._login()
        sid = self._sid(tokens["access"])
        renewed = self._refresh(tokens["refresh"]).json()
        self.assertIsNone(cache.get(_key(sid)).get("grace"))
        self.assertIsNotNone(cache.get(_grace_key(sid)))
        # The second tab still gets the same pair within the window.
        self.assertEqual(self._refresh(tokens["refresh"]).json()["refresh"], renewed["refresh"])
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {renewed['access']}")
        client.post("/api/users/logout/", {}, format="json")
        self.assertIsNone(cache.get(_grace_key(sid)))

    def test_sign_in_prunes_ended_sessions_from_the_device_index(self):
        from core.applications.users.sessions import _user_key

        old = self._login("Old phone")
        cache.delete(_seen_key(self._sid(old["access"])))  # it idled out
        self._login("New phone")
        self.assertEqual(len(cache.get(_user_key(self.user.pk))), 1)
