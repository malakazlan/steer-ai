"""The affordance store (step-5 design 3.4, 3.5, amended by section 12, [V2.213]; PR 5.3): what
worked, per (app or host, element shape, intent), so the next action on the same shape starts
with the rung that worked.

Facts are data: the module holds the teach, miss and state rules only. Which rung works where
exists only as learned entries ([V2.199] Q8, no seed file).

- The key holds the kind (`app` or `host`), `where` (the scope Document URL's host for a web
  page, else the process image name casefolded), the UIA role, the AriaRole or `-`, the sorted
  capability tokens and the intent. No name, text, box, URL path or automation id; only the host
  is user data. Any unread input gives no key: nothing is read, nothing is written.
- An entry holds per-rung and per-aim counts, evidence tokens (the teaching records' effect
  classes) and its state. The top rung is the highest `ok - miss`, ties in seed order. Trusted
  when the top rung has `ok >= 3` and no consecutive miss (SA 5.12); only a trusted entry moves
  its top rung first, never adding or removing a rung. A miss of the top rung sent first by a
  trusted entry demotes it to probation; the top rung's second consecutive miss evicts (deletes)
  it. Other rungs' misses are counted and never change the state.
- A record teaches only when `verified` at R0/R1: a read and True read-back for an intent with a
  read-back, a strong class otherwise; never with `unknown`, an unread fact, `frame_changed` or
  `windows_changed`. Only a sent `no_effect` or `read_false` is a miss, and a miss never creates
  an entry. Nothing is read or written above R1.
- At rest: one DPAPI-encrypted file per entry (purpose entropy), named by an HMAC-SHA256 of the
  key under the store's own DPAPI-protected secret, so no host or app name is in a file name.
  The secret is created by a hard link that fails when the name exists, so a racing creator can
  never swap it (#121). Anything unreadable, forged, expired or of another version is a miss and
  is deleted, never a crash; an unreadable secret empties the store.

Recorded limit ([V2.213] 4): two apps hosted by one process share a `where`, so they may share an
entry; the cost is at most one wasted rung. There is no list of refused processes.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, get_args

from steerai.loop2.act_types import SENT_OUTCOMES, AimToken, Intent, Rung, RungOutcome
from steerai.loop2.ladder import READ_BACK_INTENTS, SEED, STRONG
from steerai.world.effects import EffectClass, Observed, top_document
from steerai.world.elements import Element

if TYPE_CHECKING:
    from steerai.loop2.act_types import RungRecord
    from steerai.orchestrator.contracts import Risk
    from steerai.world.model import Snapshot

Protect = Callable[..., bytes]
"""`platform.dpapi.protect` / `unprotect`, or a fake in the pure tests (as `plan_cache.Protect`)."""
State = Literal["probation", "trusted", "evicted"]
FORMAT_VERSION: Final = 1
TRUSTED_AFTER: Final = 3
"""The top rung's verified successes before an entry is trusted (SA 5.12, [V2.213] 1)."""
EVICTED_AFTER: Final = 2
"""The top rung's consecutive misses that evict an entry (SA 5.12, [V2.213] 1)."""
ENTRY_ENTROPY: Final = b"steer-affordance-entry-v1"
SECRET_ENTROPY: Final = b"steer-affordance-secret-v1"
SUFFIX: Final = ".aff"

_LOW: Final[frozenset[Risk]] = frozenset({"R0", "R1"})
_MISSES: Final[frozenset[RungOutcome]] = frozenset({"no_effect", "read_false"})
_WINDOW_TOKENS: Final = frozenset({"frame_changed", "windows_changed"})
_RUNGS: Final = frozenset(get_args(Rung)) - {"SIV"}
_AIMS: Final = frozenset(get_args(AimToken))
_INTENTS: Final = frozenset(get_args(Intent))
_CLASSES: Final = frozenset(get_args(EffectClass))
_STORED_STATES: Final = frozenset({"probation", "trusted"})
_SECRET_BYTES: Final = 32
_NAME_HEX: Final = 40
_DAY_S: Final = 86_400


def _discard(path: Path) -> None:
    """Best-effort removal: a file that cannot be removed is left for the next read, never an
    error for the action."""
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class AffordanceParams:
    """The store's guards, supplied by the caller ([V2.213] 5): no probe has measured them yet,
    so the module holds no value and no default instance."""

    ttl_days: int
    """An entry unused for more than this many days is a miss and is deleted."""
    max_entries: int
    """At most this many entries; the oldest by last use are dropped on write."""

    def __post_init__(self) -> None:
        if self.ttl_days < 1 or self.max_entries < 1:
            raise ValueError("affordance params must be positive")


@dataclass(frozen=True, slots=True)
class AffordanceKey:
    kind: Literal["app", "host"]
    where: str = field(repr=False)
    role: str
    aria: str
    caps: tuple[str, ...]
    intent: Intent

    @classmethod
    def of(cls, observed: Observed, element: Element, intent: Intent) -> AffordanceKey | None:
        """The key of `element` in `observed`, or None when any input it uses is unread: the
        capabilities; for a web element (under a Document) the scope Document's URL host and
        the AriaRole map. An element under no Document is keyed by its process; it has no
        AriaRole (`-`). An element missing from a read AriaRole map has none (`-`)."""
        snapshot = observed.snapshot
        if not snapshot.caps_read:
            return None
        caps = tuple(sorted(element.caps))
        scope = _scope_document(snapshot, element)
        if scope is None:
            where = snapshot.process.casefold()
            if not where:
                return None
            return cls("app", where, element.role, "-", caps, intent)
        top = top_document(snapshot)
        if top is None or top.id != scope.id:
            return None
        host = _host(observed.document_url)
        roles = observed.aria_roles
        if host is None or roles is None or not element.runtime_id:
            return None
        aria = roles.get(element.runtime_id) or "-"
        return cls("host", host, element.role, aria, caps, intent)

    def text(self) -> str:
        return json.dumps(
            [self.kind, self.where, self.role, self.aria, list(self.caps), self.intent],
            ensure_ascii=False,
        )


def _scope_document(snapshot: Snapshot, element: Element) -> Element | None:
    """The outermost Document holding `element` (itself included), or None."""
    by_id = {e.id: e for e in snapshot.elements}
    outermost = element if element.role == "Document" else None
    parent = element.parent_id
    for _ in range(len(snapshot.elements)):
        node = by_id.get(parent) if parent is not None else None
        if node is None:
            break
        if node.role == "Document":
            outermost = node
        parent = node.parent_id
    return outermost


def _host(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        return None
    return host.casefold() if host else None


@dataclass(frozen=True, slots=True)
class Counts:
    ok: int
    miss: int
    consecutive_miss: int
    last_day: int


@dataclass(frozen=True, slots=True)
class Entry:
    key: AffordanceKey
    methods: Mapping[Rung, Counts]
    aims: Mapping[AimToken, Counts]
    evidence: tuple[str, ...]
    state: State
    version: int

    @property
    def last_day(self) -> int:
        return max(c.last_day for c in (*self.methods.values(), *self.aims.values()))


def teaches(record: RungRecord, intent: Intent) -> bool:
    """[V2.213] 2: a verified record with no `unknown`, no unread fact and no frame or window
    change; for an intent with a read-back the read-back was read and is True, otherwise a
    strong class. `own_state` and `focus` are not strong, so they never teach by themselves."""
    if record.outcome != "verified":
        return False
    if "unknown" in record.classes or record.unread or record.tokens & _WINDOW_TOKENS:
        return False
    if intent in READ_BACK_INTENTS:
        return record.read_back is True
    return bool(record.classes & STRONG)


def top_rung(entry: Entry) -> Rung:
    """The rung with the highest `ok - miss`; ties in the intent's seed order."""
    seed = SEED.get(entry.key.intent, ())

    def rank(rung: Rung) -> tuple[int, int, str]:
        counts = entry.methods[rung]
        place = seed.index(rung) if rung in seed else len(seed)
        return (counts.miss - counts.ok, place, rung)

    return min(entry.methods, key=rank)


def _trusted(entry: Entry) -> bool:
    counts = entry.methods[top_rung(entry)]
    return counts.ok >= TRUSTED_AFTER and counts.consecutive_miss == 0


def _success(counts: Counts | None, day: int) -> Counts:
    if counts is None:
        return Counts(1, 0, 0, day)
    return Counts(counts.ok + 1, counts.miss, 0, day)


def _failure(counts: Counts | None, day: int) -> Counts:
    if counts is None:
        return Counts(0, 1, 1, day)
    return Counts(counts.ok, counts.miss + 1, counts.consecutive_miss + 1, day)


class Store:
    """One folder of entries. `root` is the caller's (the live path is wired by 5.8). Nothing
    imports the store yet but `ready()`'s stub registry list; the runner wiring is 5.7."""

    def __init__(
        self,
        *,
        root: Path,
        protect: Protect,
        unprotect: Protect,
        clock: Callable[[], float],
        params: AffordanceParams,
    ) -> None:
        self._root = root
        self._protect = protect
        self._unprotect = unprotect
        self._clock = clock
        self._params = params
        self._secret: bytes | None = None

    def lookup(self, key: AffordanceKey, *, risk: Risk) -> Entry | None:
        """The entry for `key`, or None: above R1, absent, unreadable or expired (deleted)."""
        if risk not in _LOW:
            return None
        return self._load(key, self._path(key))

    def order(
        self, key: AffordanceKey, allowed: tuple[Rung, ...], *, risk: Risk
    ) -> tuple[Rung, ...] | None:
        """`allowed` with a trusted entry's top rung moved first; None when nothing reorders
        (above R1, no entry, not trusted, or the top rung is not allowed)."""
        entry = self.lookup(key, risk=risk)
        if entry is None or entry.state != "trusted":
            return None
        top = top_rung(entry)
        if top not in allowed:
            return None
        return (top, *(r for r in allowed if r != top))

    def learn(self, key: AffordanceKey, records: Sequence[RungRecord], *, risk: Risk) -> None:
        """One action's records ([V2.213] 1-3). SIV records and records rated above R1 are
        ignored; a teaching record creates the entry first, then the action's misses count."""
        if risk not in _LOW:
            return
        kept = [r for r in records if r.rung != "SIV" and r.risk in _LOW]
        teaching = [r for r in kept if teaches(r, key.intent)]
        misses = [r for r in kept if r.outcome in _MISSES]
        if not teaching and not misses:
            return
        path = self._path(key)
        before = self._load(key, path)
        if before is None and not teaching:
            return
        day = self._today()
        methods: dict[Rung, Counts] = dict(before.methods) if before else {}
        aims: dict[AimToken, Counts] = dict(before.aims) if before else {}
        evidence: set[str] = set(before.evidence) if before else set()
        for record in teaching:
            methods[record.rung] = _success(methods.get(record.rung), day)
            if record.aim is not None:
                aims[record.aim] = _success(aims.get(record.aim), day)
            evidence.update(record.classes)
        for record in misses:
            methods[record.rung] = _failure(methods.get(record.rung), day)
            if record.aim is not None:
                aims[record.aim] = _failure(aims.get(record.aim), day)
        entry = Entry(key, methods, aims, tuple(sorted(evidence)), "probation", FORMAT_VERSION)
        if before is not None:
            top = top_rung(before)
            if methods[top].consecutive_miss >= EVICTED_AFTER:
                _discard(path)
                return
            sent = [r for r in kept if r.outcome in SENT_OUTCOMES]
            if (
                before.state == "trusted"
                and sent
                and sent[0].rung == top
                and sent[0].outcome in _MISSES
            ):
                self._write(path, entry)  # demoted: probation whatever the new top shows
                return
        created = before is None
        self._write(path, replace(entry, state="trusted" if _trusted(entry) else "probation"))
        if created:
            self._cap(keep=path)

    # ---- files -------------------------------------------------------------------------------

    def _today(self) -> int:
        return int(self._clock() // _DAY_S)

    def _expired(self, entry: Entry) -> bool:
        return self._today() - entry.last_day > self._params.ttl_days

    def _path(self, key: AffordanceKey) -> Path:
        name = hmac.new(self._key_secret(), key.text().encode(), hashlib.sha256).hexdigest()
        return self._root / f"{name[:_NAME_HEX]}{SUFFIX}"

    def _load(self, key: AffordanceKey, path: Path) -> Entry | None:
        if not path.exists():
            return None
        try:
            entry = self._decode(path.read_bytes())
        except (OSError, ValueError, KeyError, TypeError):
            _discard(path)
            return None
        if entry.key != key or self._expired(entry):  # copied over another key's name, or stale
            _discard(path)
            return None
        return entry

    def _key_secret(self) -> bytes:
        """The HMAC secret for file names. One that cannot be read empties the store: no entry
        can be found under a new secret anyway."""
        if self._secret is not None:
            return self._secret
        path = self._root / "secret.bin"
        self._root.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                blob: bytes | None = path.read_bytes()
            except FileNotFoundError:
                blob = None
            except OSError:
                blob = b""
            try:
                if blob is None:
                    secret = self._create_secret(path)
                else:
                    secret = self._unprotect(blob, entropy=SECRET_ENTROPY)
            except (OSError, ValueError):
                secret = b""
            if len(secret) == _SECRET_BYTES:
                self._secret = secret
                return secret
            self._empty(path)
        raise OSError("affordance store secret could not be created")

    def _create_secret(self, path: Path) -> bytes:
        """A fresh secret, written to a temporary file and hard-linked onto the name. The link
        fails when the name exists: a racing creator wins and its secret is read back; an
        existing secret is never overwritten ([V2.202], #121)."""
        fresh = secrets.token_bytes(_SECRET_BYTES)
        temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.tmp")
        try:
            temporary.write_bytes(self._protect(fresh, entropy=SECRET_ENTROPY))
            try:
                os.link(temporary, path)
            except FileExistsError:
                return self._unprotect(path.read_bytes(), entropy=SECRET_ENTROPY)
        finally:
            _discard(temporary)
        return fresh

    def _empty(self, secret_path: Path) -> None:
        _discard(secret_path)
        for stale in (*self._root.glob(f"*{SUFFIX}"), *self._root.glob("*.tmp")):
            _discard(stale)

    def _cap(self, *, keep: Path) -> None:
        """At most `max_entries` files: the oldest by last use go first ([V2.213] 5). Decrypts
        every entry (design Notes: P9 measures only the lookup)."""
        files = [p for p in sorted(self._root.glob(f"*{SUFFIX}")) if p != keep]
        if len(files) < self._params.max_entries:
            return
        aged: list[tuple[int, str, Path]] = []
        for path in files:
            try:
                entry = self._decode(path.read_bytes())
            except (OSError, ValueError, KeyError, TypeError):
                _discard(path)
                continue
            aged.append((entry.last_day, path.name, path))
        aged.sort()
        for _, _, path in aged[: max(0, len(aged) + 1 - self._params.max_entries)]:
            _discard(path)

    def _write(self, path: Path, entry: Entry) -> None:
        """Whole or absent; a failed write leaves no temporary file and raises OSError."""
        payload = {
            "version": entry.version,
            "key": json.loads(entry.key.text()),
            "methods": {r: _counts_out(c) for r, c in sorted(entry.methods.items())},
            "aims": {a: _counts_out(c) for a, c in sorted(entry.aims.items())},
            "evidence": list(entry.evidence),
            "state": entry.state,
        }
        blob = self._protect(json.dumps(payload).encode(), entropy=ENTRY_ENTROPY)
        temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.tmp")
        try:
            temporary.write_bytes(blob)
            temporary.replace(path)
        except OSError:
            _discard(temporary)
            raise

    def _decode(self, blob: bytes) -> Entry:
        data = json.loads(self._unprotect(blob, entropy=ENTRY_ENTROPY).decode())
        if not isinstance(data, dict) or data["version"] != FORMAT_VERSION:
            raise ValueError("format version")
        key = _key_in(data["key"])
        methods: dict[Rung, Counts] = _counts_map(data["methods"], _RUNGS)
        aims: dict[AimToken, Counts] = _counts_map(data["aims"], _AIMS)
        evidence = data["evidence"]
        if not methods or not isinstance(evidence, list) or not set(evidence) <= _CLASSES:
            raise ValueError("methods or evidence")
        state = data["state"]
        if state not in _STORED_STATES:
            raise ValueError("state")
        entry = Entry(key, methods, aims, tuple(evidence), state, FORMAT_VERSION)
        if state == "trusted" and not _trusted(entry):
            raise ValueError("counts disagree with the state")
        return entry


def _counts_out(counts: Counts) -> list[int]:
    return [counts.ok, counts.miss, counts.consecutive_miss, counts.last_day]


def _counts_map(raw: Any, names: frozenset[str]) -> dict[Any, Counts]:  # Any: parsed JSON
    if not isinstance(raw, dict):
        raise TypeError("counts map")
    out: dict[Any, Counts] = {}  # Any: keys are checked against `names`, a Literal's members
    for name, values in raw.items():
        if (
            name not in names
            or not isinstance(values, list)
            or len(values) != len(Counts.__slots__)
        ):
            raise ValueError("counts entry")
        if not all(type(v) is int and v >= 0 for v in values):
            raise ValueError("counts values")
        ok, miss, consecutive, day = values
        if consecutive > miss:
            raise ValueError("consecutive misses exceed misses")
        out[name] = Counts(ok, miss, consecutive, day)
    return out


def _key_in(raw: Any) -> AffordanceKey:  # Any: parsed JSON, checked field by field
    kind, where, role, aria, caps, intent = raw
    if kind not in ("app", "host") or intent not in _INTENTS:
        raise ValueError("key kind or intent")
    if not all(isinstance(v, str) and v for v in (where, role, aria)):
        raise ValueError("key text")
    if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
        raise ValueError("key caps")
    return AffordanceKey(kind, where, role, aria, tuple(caps), intent)
