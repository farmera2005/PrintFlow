"""The six digits on somebody's phone, and what they have to agree with.

RFC 6238, which is RFC 4226 counting in thirty-second steps instead of by
button presses: HMAC the step number with a shared secret, take four bytes out
of the digest at an offset the digest itself names, and read the last six
decimal digits. The phone and the server never speak; they agree because they
are both looking at the clock.

Implemented here on `hmac` and `hashlib` rather than through a library, for the
same reason web push is: it is thirty lines of a specification that has not
moved since 2011, against a dependency this application would otherwise not
have. The tests check it against `pyotp` — somebody else's implementation —
because an implementation that agrees with itself proves nothing.

The awkward parts are all in the defaults, which are not ours to choose. Every
authenticator in circulation assumes SHA-1, six digits and thirty seconds, and
most of them ignore an otpauth:// URI that says otherwise. SHA-1 is not a
weakness here — HMAC-SHA1 is not broken, and the secret is the thing being
protected, not the digest — but the reflex to "fix" it is strong and would
leave a shop with a phone that shows the wrong numbers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

# What every authenticator app assumes, and most will not be told otherwise.
DIGITS = 6
STEP = 30
DIGEST = hashlib.sha1

# 160 bits, which is the size RFC 4226 recommends and what a SHA-1 HMAC key
# wants. Twenty bytes is also thirty-two base32 characters — short enough to
# type in by hand when a camera will not focus.
SECRET_BYTES = 20

# How far out of step a phone is allowed to be. One step either side, so a
# clock up to thirty seconds adrift still works and a code stays usable while
# somebody finishes typing it. Wider would be sloppy: every extra step is
# another code an attacker may guess.
WINDOW = 1


def generate_secret() -> str:
    """A new shared secret, base32 as every authenticator expects it."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _key(secret: str) -> bytes:
    """base32 back to bytes, forgiving the things people retype.

    Spaces because authenticator apps display the secret in groups of four,
    lower case because some of them show it that way, and padding because
    whether it is there depends on who generated it.
    """
    cleaned = secret.strip().replace(" ", "").upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8), casefold=True)


def code_for(secret: str, counter: int) -> str:
    """The six digits for one thirty-second step."""
    digest = hmac.new(_key(secret), struct.pack(">Q", counter), DIGEST).digest()
    # The last nibble of the digest says where in the digest to read from.
    # Dynamic truncation: it keeps the result from depending on a fixed part
    # of the hash.
    offset = digest[-1] & 0x0F
    chunk = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFF_FFFF
    return str(chunk % (10**DIGITS)).zfill(DIGITS)


def counter_at(when: float | None = None) -> int:
    return int((when if when is not None else time.time()) // STEP)


def check(secret: str, code: str, *, when: float | None = None, after: int = 0) -> int | None:
    """Which step this code belongs to, or None if it belongs to none of them.

    Returns the counter rather than a boolean so the caller can write it down.
    That is the replay defence and it matters more than it looks: a six-digit
    code is valid for up to ninety seconds here, and anybody who reads it over
    a shoulder or out of a log can use it again inside that window unless the
    one it belongs to is remembered and refused.

    `after` is the last counter this account already used. Anything at or
    below it is refused even when the arithmetic is right.
    """
    cleaned = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(cleaned) != DIGITS:
        return None
    now = counter_at(when)
    for counter in range(now - WINDOW, now + WINDOW + 1):
        if counter <= after:
            continue
        # compare_digest rather than ==, so the time taken says nothing about
        # how many leading digits were right.
        if hmac.compare_digest(code_for(secret, counter), cleaned):
            return counter
    return None


def provisioning_uri(secret: str, *, account: str, issuer: str = "PrintFlow") -> str:
    """The otpauth:// URI an authenticator reads out of a QR code.

    The issuer appears twice on purpose. It is a path prefix because that is
    how an app labels the entry in its list, and a query parameter because
    that is where the specification actually defines it — apps read one or the
    other and nobody has ever agreed which.
    """
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}"
        f"?secret={secret}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP}"
    )


def qr_svg(uri: str) -> str:
    """The same URI as something a camera can read.

    SVG rather than a PNG: it is text, so it travels in the same JSON as
    everything else on the page, and it stays sharp on whatever is pointed at
    it. Error correction at the default level — this is read once, from a
    screen, in good light.
    """
    import io

    import segno

    out = io.BytesIO()
    segno.make(uri, error="m").save(
        out, kind="svg", scale=5, border=2, dark="#0f172a", light="#ffffff", xmldecl=False
    )
    return out.getvalue().decode("utf-8")


# --------------------------------------------------------------------------
# Recovery codes
# --------------------------------------------------------------------------
#
# The thing that stops a second factor becoming a locked door. A phone gets
# dropped down a drain, and without these the shop's own PrintFlow is shut to
# them until somebody with database access intervenes.
#
# Stored hashed, like passwords, because they are passwords — a list of them
# in the clear in the database is a list of ways past the second factor. Shown
# once, at the moment they are generated, and never again.

RECOVERY_CODES = 10
RECOVERY_GROUPS = 2
RECOVERY_GROUP_LENGTH = 5
# No letters that get misread off a screen and typed back wrong: no O/0, no
# I/1/L. Twenty-eight symbols over ten characters is still comfortably more
# than anybody will guess.
RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def generate_recovery_codes(count: int = RECOVERY_CODES) -> list[str]:
    codes = []
    for _ in range(count):
        groups = [
            "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_GROUP_LENGTH))
            for _ in range(RECOVERY_GROUPS)
        ]
        codes.append("-".join(groups))
    return codes


def normalise_recovery(code: str) -> str:
    """What somebody typed, as what was generated.

    People retype these off paper: with the hyphen or without it, in capitals,
    with a stray space. All of those are the same code.
    """
    return "".join(ch for ch in str(code or "").lower() if ch.isalnum())
