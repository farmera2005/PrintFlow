"""Web push: the two specifications a browser's push service insists on.

A push notification is not a message to a browser. It is an *encrypted blob*
handed to whichever push service that browser trusts — Google's for Chrome,
Mozilla's for Firefox, Apple's for Safari — which forwards it without being
able to read it. Two RFCs make that work and both have to be right or the
service rejects the POST:

* **RFC 8291** encrypts the payload to a key pair the browser generated and
  never shared with anyone but this server. The push service relays ciphertext.
* **RFC 8292 (VAPID)** signs the request so the push service knows which
  application server sent it, and has somebody to contact about abuse. The
  signature is over the push service's own origin, so a token stolen from one
  request cannot be replayed at another service.

Written against `cryptography`, which PrintFlow already depends on, rather than
pulling in a push library. Not for the fun of it: every one of those brings a
synchronous HTTP client into an application that is async throughout, and a
self-hosted shop is the one that has to notice each new dependency's security
advisories. Nothing here invents a primitive — it is ECDH, HKDF, AES-GCM and
an ES256 JWT, each from `cryptography`, composed the way the RFCs set out. The
tests check the result against an independent implementation rather than
against this code's own idea of what it did.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils as asym_utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CURVE = ec.SECP256R1()

# One record, which is all PrintFlow ever sends: the spec allows a stream of
# them and no push service accepts a payload big enough to need two.
RECORD_SIZE = 4096
# Every push service caps the payload well below the record size. Chrome's is
# 4096 bytes of *ciphertext*, so the plaintext has to leave room for the
# delimiter and the AES-GCM tag.
MAX_PAYLOAD = RECORD_SIZE - 17 - 16

# How long a push service should hold the message for a device that is offline.
# Four hours: a fault that was dealt with before breakfast should not arrive at
# lunchtime, and a phone that was in a pocket all morning should still hear
# about the print that failed at nine.
DEFAULT_TTL = 4 * 60 * 60

# VAPID tokens are short-lived by design; a push service rejects anything
# further out than 24 hours. Twelve is comfortably inside that and means a
# clock a few hours adrift still produces a token everyone accepts.
TOKEN_LIFETIME = 12 * 60 * 60


def b64(raw: bytes) -> str:
    """base64url, unpadded — the only encoding anything in web push uses."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    """The same, backwards, tolerating padding a browser may or may not send."""
    padded = text.strip() + "=" * (-len(text.strip()) % 4)
    return base64.urlsafe_b64decode(padded)


@dataclass(frozen=True)
class Keys:
    """This server's identity to every push service it talks to.

    Generated once and then fixed: the public key is baked into every browser
    subscription made against it, so regenerating these silently invalidates
    every device already signed up.
    """

    private: str
    public: str

    def private_key(self) -> ec.EllipticCurvePrivateKey:
        return ec.derive_private_key(int.from_bytes(unb64(self.private), "big"), CURVE)


def generate_keys() -> Keys:
    key = ec.generate_private_key(CURVE)
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return Keys(private=b64(private), public=b64(public))


def _origin(endpoint: str) -> str:
    """The push service's own origin, which is what a VAPID token is good for.

    Scoping the signature this way is the point of it: a token overheard on the
    way to one push service cannot be replayed at another.
    """
    parsed = urlparse(endpoint)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Not a push endpoint: {endpoint!r}")
    return f"{parsed.scheme}://{parsed.netloc}"


def _es256(private: ec.EllipticCurvePrivateKey, signing_input: bytes) -> bytes:
    """A JWS signature: the two 32-byte halves, not the DER a library returns."""
    der = private.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = asym_utils.decode_dss_signature(der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def vapid_headers(keys: Keys, endpoint: str, subject: str, *, now: float | None = None) -> dict[str, str]:
    """Who is sending this, provably, and where to complain about it.

    `subject` is a mailto: or https: the push service can use to reach the
    operator. It is required — services reject a token without one — and it is
    the shop's own contact rather than anything of ours, since they are the one
    sending.
    """
    issued = int(now if now is not None else time.time())
    header = b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64(
        json.dumps(
            {"aud": _origin(endpoint), "exp": issued + TOKEN_LIFETIME, "sub": subject},
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    signature = b64(_es256(keys.private_key(), signing_input))
    return {
        "Authorization": f"vapid t={header}.{claims}.{signature}, k={keys.public}",
    }


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None,
            ephemeral: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """One aes128gcm record, readable only by the browser that subscribed.

    The shape of it, which is RFC 8291 §3 and worth reading alongside:

    The browser gave us a public key (`p256dh`) and a shared secret (`auth`)
    when it subscribed. We make a throwaway key pair, agree an ECDH secret with
    its public key, and mix that with the auth secret to get a pseudo-random
    key — the auth secret is what stops a push service that has seen the public
    keys from deriving the same thing. From that come the content key and the
    nonce, and the record carries our throwaway public key in the clear so the
    browser can repeat the agreement.

    `salt` and `ephemeral` are injectable for the tests only: both are random
    in every real call, and a reused salt with a reused key is the one way to
    break AES-GCM outright.
    """
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(
            f"Push payload is {len(payload)} bytes; push services take at most {MAX_PAYLOAD}."
        )
    client_public_raw = unb64(p256dh)
    auth_secret = unb64(auth)
    client_public = ec.EllipticCurvePublicKey.from_encoded_point(CURVE, client_public_raw)

    server_key = ephemeral or ec.generate_private_key(CURVE)
    server_public_raw = server_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    shared = server_key.exchange(ec.ECDH(), client_public)

    # The auth secret is the salt here, and the two public keys are the info.
    # Binding both keys in is what ties this secret to this one subscription.
    prk = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + client_public_raw + server_public_raw,
    ).derive(shared)

    record_salt = salt if salt is not None else os.urandom(16)
    content_key = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=record_salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(prk)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=record_salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(prk)

    # 0x02 rather than 0x01: this is the last record, and a browser told
    # otherwise waits for one that never comes.
    ciphertext = AESGCM(content_key).encrypt(nonce, payload + b"\x02", None)

    return (
        record_salt
        + RECORD_SIZE.to_bytes(4, "big")
        + len(server_public_raw).to_bytes(1, "big")
        + server_public_raw
        + ciphertext
    )


@dataclass(frozen=True)
class Subscription:
    """What a browser hands over when it agrees to be notified."""

    endpoint: str
    p256dh: str
    auth: str

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> Subscription:
        keys = raw.get("keys") or {}
        return cls(
            endpoint=str(raw.get("endpoint") or "").strip(),
            p256dh=str(keys.get("p256dh") or "").strip(),
            auth=str(keys.get("auth") or "").strip(),
        )

    def valid(self) -> bool:
        """Whether this is worth storing, checked by trying the maths on it.

        A subscription with a malformed key is a device that can never be sent
        to, and finding that out at save time is a message the operator can act
        on. Finding out at send time is a failure in a background job.
        """
        if not self.endpoint.startswith(("http://", "https://")):
            return False
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(CURVE, unb64(self.p256dh))
            return len(unb64(self.auth)) == 16
        except (ValueError, Exception):  # noqa: B014 - cryptography raises several
            return False


def request_for(
    keys: Keys, subscription: Subscription, payload: bytes, *, subject: str,
    ttl: int = DEFAULT_TTL, urgency: str | None = None,
) -> tuple[str, dict[str, str], bytes]:
    """Everything needed to POST one push, ready for any HTTP client.

    Split out from sending it so the hard part — the part with the keys in —
    can be tested without a network, and so the caller owns the client and its
    timeouts, as everything else in PrintFlow does.
    """
    body = encrypt(payload, subscription.p256dh, subscription.auth)
    headers = {
        "TTL": str(ttl),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(body)),
        **vapid_headers(keys, subscription.endpoint, subject),
    }
    if urgency:
        headers["Urgency"] = urgency
    return subscription.endpoint, headers, body


# A push service says a subscription is finished with one of these, and it
# means the browser is never coming back for it — the person cleared their site
# data, uninstalled, or revoked permission. Anything else is this delivery
# failing and the device is kept.
GONE = (404, 410)
