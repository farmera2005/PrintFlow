"""Slowing down somebody guessing.

PrintFlow had no limit on sign-in attempts at all, which mattered less when a
password was the only thing in the way — a good one is not guessable at any
rate a network allows. A TOTP code is six digits. A million guesses at a few
hundred a second is under an hour, and a second factor that can be brute
forced is decoration.

So both steps are counted, and the counting is deliberately crude:

**In memory, not in the database.** A failed guess must cost the attacker
something and the defender nothing; a write per attempt is a way to make the
database the thing that falls over. PrintFlow is one process on one machine,
so a dict is the whole mechanism. A restart forgets everything, which is a
real limit and the right trade — the alternative is a lockout table somebody
has to clear by hand when it gets a legitimate user.

**Keyed on the account, not the caller's address.** Behind a Cloudflare tunnel
every request arrives from the same handful of addresses, so an address is not
a person. Keying on the username means an attacker can lock out an account
they know the name of — but "cannot sign in for fifteen minutes" is a smaller
harm than "anybody can grind six digits", and it is visible, which a quiet
brute force is not.

**It delays rather than locks.** The window slides, so a legitimate person
who mistyped twice waits and gets back in without anybody intervening.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

# Generous enough that fat fingers and a phone whose clock is drifting do not
# trip it, tight enough that a million codes is not reachable this decade.
MAX_ATTEMPTS = 8
WINDOW_SECONDS = 15 * 60

# A cap on how many accounts are tracked at once, so somebody posting a
# thousand invented usernames cannot grow this without bound. Oldest first:
# an attacker filling it with junk evicts their own entries as fast as ours.
MAX_TRACKED = 2048


@dataclass
class _Attempts:
    stamps: list[float] = field(default_factory=list)


_seen: dict[str, _Attempts] = {}


def _prune(now: float) -> None:
    for key in [k for k, v in _seen.items() if not v.stamps or now - v.stamps[-1] > WINDOW_SECONDS]:
        _seen.pop(key, None)
    while len(_seen) > MAX_TRACKED:
        _seen.pop(next(iter(_seen)), None)


def retry_after(key: str, *, now: float | None = None) -> int:
    """Seconds to wait, or 0 to go ahead.

    Asked before the password is checked, so a locked-out account costs
    nothing to refuse — no hashing, no database read.
    """
    now = now if now is not None else time.time()
    record = _seen.get(key.lower())
    if record is None:
        return 0
    fresh = [stamp for stamp in record.stamps if now - stamp < WINDOW_SECONDS]
    record.stamps = fresh
    if len(fresh) < MAX_ATTEMPTS:
        return 0
    # The window slides off the oldest attempt that is still counting.
    return max(1, int(WINDOW_SECONDS - (now - fresh[0])) + 1)


def failed(key: str, *, now: float | None = None) -> None:
    now = now if now is not None else time.time()
    _prune(now)
    record = _seen.setdefault(key.lower(), _Attempts())
    record.stamps.append(now)
    # Keep only what the window can still care about, so one account under
    # sustained attack does not accumulate a list forever.
    record.stamps = record.stamps[-MAX_ATTEMPTS:]


def succeeded(key: str) -> None:
    """A correct answer clears the slate for that account."""
    _seen.pop(key.lower(), None)


def forget_everything() -> None:
    """For the tests, and for nothing else."""
    _seen.clear()
