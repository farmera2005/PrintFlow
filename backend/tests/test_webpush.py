"""The two specifications a push service insists on, checked from outside.

PrintFlow speaks web push itself rather than through a push library, so these
tests cannot be "does our encryption agree with our decryption" — that passes
for any pair of functions that undo each other, including two that are wrong
in the same direction. A browser is going to decrypt this with somebody else's
code, so somebody else's code is what checks it here: `http_ece`, which is
Mozilla's, and `py_vapid`, which is the reference for the signature. Both are
test-only dependencies and nothing in the application imports them.

The negative controls matter as much as the round trip. A signature check that
accepts a tampered token is not a signature check, and a round trip that
succeeds with the wrong auth secret means the auth secret is not being mixed
in — which is exactly the mistake that would let the push service itself read
every notification a shop ever sends.
"""

from __future__ import annotations

import json
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.services import webpush

http_ece = pytest.importorskip("http_ece", reason="test-only reference implementation")
py_vapid = pytest.importorskip("py_vapid", reason="test-only reference implementation")


class Browser:
    """A stand-in for the half of this that PrintFlow does not write.

    A browser generates a key pair and an auth secret when somebody allows
    notifications, hands over the public halves, and keeps the private key
    where nothing — not this server, not the push service — can reach it.
    """

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)

    @property
    def p256dh(self) -> str:
        return webpush.b64(
            self.key.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )

    @property
    def auth_b64(self) -> str:
        return webpush.b64(self.auth)

    def read(self, body: bytes) -> bytes:
        return http_ece.decrypt(
            body, private_key=self.key, auth_secret=self.auth, version="aes128gcm"
        )

    def subscription(self, endpoint: str = "https://push.example.invalid/f/abc") -> webpush.Subscription:
        return webpush.Subscription(endpoint, self.p256dh, self.auth_b64)


class TestTheEncryption:
    def test_a_browser_can_read_it(self):
        browser = Browser()
        message = b'{"title":"Workshop H2D","body":"The nozzle is clogged."}'

        body = webpush.encrypt(message, browser.p256dh, browser.auth_b64)

        assert browser.read(body) == message

    def test_the_push_service_cannot(self):
        """It relays the bytes and holds both public keys. That must not be enough.

        The auth secret is the whole reason: it never leaves the browser and
        this server, and without it the shared secret cannot be derived from
        the public keys the push service can see.
        """
        browser = Browser()
        body = webpush.encrypt(b"filament has run out", browser.p256dh, browser.auth_b64)

        eavesdropper = Browser()
        eavesdropper.key = browser.key  # even holding the browser's own key pair
        with pytest.raises(Exception):
            eavesdropper.read(body)  # the auth secret is different, so it fails

    def test_two_sends_never_look_alike(self):
        """Salt and ephemeral key are fresh each time. Reusing either with
        AES-GCM is the one failure that breaks the cipher outright."""
        browser = Browser()
        one = webpush.encrypt(b"same words", browser.p256dh, browser.auth_b64)
        two = webpush.encrypt(b"same words", browser.p256dh, browser.auth_b64)

        assert one != two
        assert one[:16] != two[:16]  # the salt
        assert one[21:86] != two[21:86]  # the ephemeral public key
        assert browser.read(one) == browser.read(two) == b"same words"

    def test_the_record_is_shaped_the_way_the_spec_says(self):
        browser = Browser()
        body = webpush.encrypt(b"x", browser.p256dh, browser.auth_b64)

        assert int.from_bytes(body[16:20], "big") == webpush.RECORD_SIZE
        assert body[20] == 65  # an uncompressed P-256 point
        assert body[21] == 0x04  # …which starts with this

    def test_a_payload_too_big_to_send_is_refused_here(self):
        """Rather than at the push service, which answers 413 into a log."""
        browser = Browser()
        with pytest.raises(ValueError, match="at most"):
            webpush.encrypt(b"x" * 5000, browser.p256dh, browser.auth_b64)

    def test_the_biggest_one_that_fits_still_works(self):
        browser = Browser()
        payload = b"y" * webpush.MAX_PAYLOAD
        assert browser.read(webpush.encrypt(payload, browser.p256dh, browser.auth_b64)) == payload


class TestTheSignature:
    def _parts(self, headers: dict[str, str]) -> tuple[str, str, str]:
        token = headers["Authorization"].split("t=")[1].split(",")[0]
        header, claims, signature = token.split(".")
        return header, claims, signature

    def test_the_reference_implementation_accepts_it(self):
        keys = webpush.generate_keys()
        headers = webpush.vapid_headers(
            keys, "https://fcm.googleapis.com/fcm/send/abc", "mailto:shop@example.invalid"
        )
        header, claims, signature = self._parts(headers)

        reader = py_vapid.Vapid02.from_raw_public(keys.public.encode())
        assert reader.verify_token(f"{header}.{claims}".encode(), signature) is True

    def test_a_tampered_token_does_not_verify(self):
        keys = webpush.generate_keys()
        header, claims, signature = self._parts(
            webpush.vapid_headers(keys, "https://push.example.invalid/x", "mailto:a@b.invalid")
        )
        bent = signature[:-4] + ("AAAA" if not signature.endswith("AAAA") else "BBBB")

        reader = py_vapid.Vapid02.from_raw_public(keys.public.encode())
        assert reader.verify_token(f"{header}.{claims}".encode(), bent) is False

    def test_somebody_else_s_key_does_not_verify(self):
        keys = webpush.generate_keys()
        header, claims, signature = self._parts(
            webpush.vapid_headers(keys, "https://push.example.invalid/x", "mailto:a@b.invalid")
        )

        stranger = py_vapid.Vapid02.from_raw_public(webpush.generate_keys().public.encode())
        assert stranger.verify_token(f"{header}.{claims}".encode(), signature) is False

    def test_the_token_is_scoped_to_the_push_service_it_is_sent_to(self):
        """A token overheard on the way to one service is no use at another."""
        keys = webpush.generate_keys()
        audiences = [
            json.loads(webpush.unb64(self._parts(
                webpush.vapid_headers(keys, endpoint, "mailto:a@b.invalid")
            )[1]))["aud"]
            for endpoint in (
                "https://fcm.googleapis.com/fcm/send/abc",
                "https://updates.push.services.mozilla.com/wpush/v2/xyz",
                "https://web.push.apple.com/Q123",
            )
        ]
        assert audiences == [
            "https://fcm.googleapis.com",
            "https://updates.push.services.mozilla.com",
            "https://web.push.apple.com",
        ]

    def test_the_public_key_rides_along(self):
        """`k=` is how the push service knows which key signed `t=`."""
        keys = webpush.generate_keys()
        headers = webpush.vapid_headers(keys, "https://push.example.invalid/x", "mailto:a@b.invalid")
        assert headers["Authorization"].split("k=")[1] == keys.public

    def test_it_expires(self):
        keys = webpush.generate_keys()
        _, claims, _ = self._parts(
            webpush.vapid_headers(
                keys, "https://push.example.invalid/x", "mailto:a@b.invalid", now=1_000_000
            )
        )
        assert json.loads(webpush.unb64(claims))["exp"] == 1_000_000 + webpush.TOKEN_LIFETIME

    def test_something_that_is_not_an_endpoint_is_refused(self):
        keys = webpush.generate_keys()
        with pytest.raises(ValueError, match="push endpoint"):
            webpush.vapid_headers(keys, "not-a-url", "mailto:a@b.invalid")


class TestTheKeys:
    def test_they_round_trip(self):
        keys = webpush.generate_keys()
        restored = webpush.Keys(keys.private, keys.public).private_key()
        assert restored.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        ) == webpush.unb64(keys.public)

    def test_every_pair_is_new(self):
        assert webpush.generate_keys().private != webpush.generate_keys().private


class TestWhatASubscriptionHasToBe:
    def test_a_real_one_passes(self):
        assert Browser().subscription().valid()

    def test_one_read_off_a_browser_payload(self):
        browser = Browser()
        found = webpush.Subscription.from_payload(
            {
                "endpoint": "https://push.example.invalid/f/abc",
                "keys": {"p256dh": browser.p256dh, "auth": browser.auth_b64},
                "expirationTime": None,
            }
        )
        assert found.valid()
        assert found.endpoint == "https://push.example.invalid/f/abc"

    @pytest.mark.parametrize(
        "broken",
        [
            {"endpoint": "", "keys": {}},
            {"endpoint": "ftp://nope/x", "keys": {}},
            {"endpoint": "https://push.example.invalid/x", "keys": {"p256dh": "zzz", "auth": "zzz"}},
        ],
    )
    def test_a_broken_one_is_caught_at_save_time(self, broken):
        """A device that can never be sent to is worth knowing about now,
        rather than as a failure inside a background job at two in the
        morning."""
        assert not webpush.Subscription.from_payload(broken).valid()

    def test_a_key_of_the_wrong_length_is_not_a_key(self):
        browser = Browser()
        short = webpush.Subscription(
            "https://push.example.invalid/x", browser.p256dh, webpush.b64(b"too short")
        )
        assert not short.valid()


class TestTheWholeRequest:
    def test_it_carries_what_a_push_service_demands(self):
        browser = Browser()
        keys = webpush.generate_keys()

        endpoint, headers, body = webpush.request_for(
            keys, browser.subscription(), b'{"title":"done"}', subject="mailto:shop@example.invalid"
        )

        assert endpoint == "https://push.example.invalid/f/abc"
        assert headers["Content-Encoding"] == "aes128gcm"
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["TTL"] == str(webpush.DEFAULT_TTL)
        assert int(headers["Content-Length"]) == len(body)
        assert headers["Authorization"].startswith("vapid t=")
        # And the body is the thing the browser will actually open.
        assert browser.read(body) == b'{"title":"done"}'
