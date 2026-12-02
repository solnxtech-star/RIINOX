"""
Emailed codes are used up only when the request that used them succeeds:
a failure later in the request must not burn the user's correct code.
"""

from __future__ import annotations

from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.test import override_settings
from rest_framework.test import APIClient

from core.applications.users.models import User
from core.applications.users.token import ACTIVATION
from core.applications.users.token import PASSWORD_RESET
from core.applications.users.token import default_token_generator as codes

PASSWORD = "Pa55-word-long!"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend")
class ActivationCodeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email="bola@shop.ng", password=PASSWORD, is_active=False, name="Bola")
        self.code = codes.make_token(self.user, ACTIVATION)
        self.client = APIClient(raise_request_exception=False)

    def _verify(self, code=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                "/api/users/activation/", {"email": "bola@shop.ng", "token": code or self.code}, format="json"
            )

    def test_the_right_code_survives_a_request_that_fails_later(self):
        with mock.patch(
            "core.applications.users.api.views.users_views.build_auth_payload", side_effect=ConnectionError("redis")
        ):
            self.assertEqual(self._verify().status_code, 500)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)  # rolled back ...
        response = self._verify()  # ... and the same code still works
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_a_failing_welcome_email_never_undoes_the_activation(self):
        with mock.patch("core.applications.users.email.ConfirmationEmail.send", side_effect=OSError("smtp down")):
            response = self._verify()
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_tapping_verify_twice_says_already_activated(self):
        self.assertEqual(self._verify().status_code, 200)
        second = self._verify()
        self.assertEqual(second.status_code, 400)
        self.assertIn("already activated", str(second.json()))

    def test_a_used_code_cannot_sign_in_again_and_wrong_codes_still_fail(self):
        self.assertEqual(self._verify().status_code, 200)
        self.assertNotIn("access", self._verify().json())  # no second sign-in from a used code
        wrong = self._verify("000000" if self.code != "000000" else "111111")
        self.assertEqual(wrong.status_code, 400)
        self.assertNotIn("already activated", str(wrong.json()))

    def test_password_reset_code_works_once(self):
        self.user.is_active = True
        self.user.save(update_fields=["is_active"])
        code = codes.make_token(self.user, PASSWORD_RESET)
        body = {"email": "bola@shop.ng", "token": code, "new_password": "N3w-pass-long!",
                "re_new_password": "N3w-pass-long!"}
        with self.captureOnCommitCallbacks(execute=True):
            first = self.client.post("/api/users/reset_password_confirm/", body, format="json")
        self.assertIn(first.status_code, (200, 204), first.content)
        with self.captureOnCommitCallbacks(execute=True):
            second = self.client.post("/api/users/reset_password_confirm/", body, format="json")
        self.assertEqual(second.status_code, 400)
