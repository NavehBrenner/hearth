"""Tests for the named drift notice and the 👍 that pins a room (ADR 0014).

Two halves, tested apart because they run as two users: the gate, which notices,
names and records an approval but changes nothing; and `gate.approve`, which runs as
root, trusts none of what the gate wrote, and does the pinning.

The reaction envelope is `fixtures/signal/reaction.json`, captured on hardware —
a real 👍 on an assistant message — with only the target timestamp edited per test.
"""

from __future__ import annotations

import copy
import json
import socket
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from gate import approve
from gate.approve import Approval, apply, not_commanders, read_approval, repin, tell_owner
from gate.signal import (
    Config,
    Membership,
    Outbound,
    Proposal,
    _apply_members,
    _handle,
    _read_entry,
    _remember_offer,
    approval,
    load_config,
    notice,
)
from test_gate import DAD_UUID, GROUP_ID, MOM_UUID, OWNER_UUID, STRANGER_UUID, WORLD, envelope

ASSISTANT_UUID = "33333333-3333-4333-8333-333333333333"
NOTICE_TS = 1786461549263
STRANGER_NUMBER = "+15555550177"
PINNED = [OWNER_UUID, MOM_UUID, DAD_UUID, ASSISTANT_UUID]

# WORLD with the assistant in its own group, as on hardware, and somewhere to send
# a notice. Both are what a real config has; WORLD predates `notify`.
APPROVAL_WORLD = WORLD.replace('socket = "/tmp/sock"', 'socket = "/tmp/sock"\nnotify = "owner-1to1"').replace(
    f'members = ["{OWNER_UUID}", "{MOM_UUID}", "{DAD_UUID}"]',
    f'members = ["{OWNER_UUID}", "{MOM_UUID}", "{DAD_UUID}", "{ASSISTANT_UUID}"]',
)


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(APPROVAL_WORLD, encoding="utf-8")
    return path


@pytest.fixture
def config(config_path: Path) -> Config:
    return load_config(config_path)


@pytest.fixture
def pair() -> Iterator[tuple[socket.socket, socket.socket]]:
    ours, theirs = socket.socketpair()
    theirs.settimeout(1.0)
    yield ours, theirs
    ours.close()
    theirs.close()


def _groups(*members: object, is_member: bool = True) -> object:
    return {
        "jsonrpc": "2.0",
        "id": "groups-1",
        "result": [{"id": GROUP_ID, "isMember": is_member, "members": list(members)}],
    }


def _member(uuid: str, number: str | None = None) -> dict[str, object]:
    return {"uuid": uuid, "number": number, "isAdmin": False}


JOINED = _groups(
    *(_member(uuid) for uuid in PINNED), _member(STRANGER_UUID, STRANGER_NUMBER)
)


def _sent(theirs: socket.socket) -> list[dict[str, object]]:
    raw = b""
    try:
        while True:
            chunk = theirs.recv(65536)
            if not chunk:
                break
            raw += chunk
    except OSError:
        pass
    parsed = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return [request for request in parsed if isinstance(request, dict)]


def _thumbs(target: int = NOTICE_TS, /, **reaction: object) -> object:
    real = copy.deepcopy(envelope("reaction"))
    assert isinstance(real, dict)
    block = real["params"]["envelope"]["dataMessage"]["reaction"]
    block["targetSentTimestamp"] = target
    block.update(reaction)
    return real


def _announced(config: Config, conn: socket.socket) -> Membership:
    """A gate that has seen the stranger join, sent its notice, and heard it land."""
    membership = Membership.closed(config)
    awaiting: dict[str, Outbound] = {}
    _apply_members(JOINED, conn, config, membership, awaiting)
    _remember_offer("drift-family-0", NOTICE_TS, membership)
    return membership


# --- The notice -------------------------------------------------------------------


def test_the_notice_names_who_arrived_with_their_number(config: Config) -> None:
    roster: dict[str, str | None] = {uuid: None for uuid in PINNED}
    roster[STRANGER_UUID] = STRANGER_NUMBER
    text, pinnable = notice(config.by_label["family"], roster)
    assert pinnable
    assert f"Added: {STRANGER_NUMBER} ({STRANGER_UUID})" in text
    assert "React \U0001f44d" in text


def test_a_hidden_number_is_said_rather_than_left_blank(config: Config) -> None:
    roster: dict[str, str | None] = {uuid: None for uuid in PINNED + [STRANGER_UUID]}
    text, _ = notice(config.by_label["family"], roster)
    assert f"Added: {STRANGER_UUID} (number not shared)" in text


def test_the_notice_names_who_left(config: Config) -> None:
    roster: dict[str, str | None] = {uuid: None for uuid in PINNED if uuid != DAD_UUID}
    text, pinnable = notice(config.by_label["family"], roster)
    assert pinnable
    assert f"Removed: {DAD_UUID}" in text


def test_an_unreadable_room_is_never_offered_for_pinning(config: Config) -> None:
    text, pinnable = notice(config.by_label["family"], None)
    assert not pinnable
    assert "React" not in text


def test_the_notice_goes_to_the_owner_and_the_number_stays_out_of_the_journal(
    config: Config,
    pair: tuple[socket.socket, socket.socket],
    capsys: pytest.CaptureFixture[str],
) -> None:
    ours, theirs = pair
    membership = Membership.closed(config)
    _apply_members(JOINED, ours, config, membership, {})
    ours.shutdown(socket.SHUT_WR)
    sends = [request for request in _sent(theirs) if request.get("method") == "send"]
    assert len(sends) == 1
    params = sends[0]["params"]
    assert isinstance(params, dict)
    assert params["recipient"] == [OWNER_UUID]
    assert STRANGER_NUMBER in str(params["message"])
    logged = capsys.readouterr().err
    assert STRANGER_NUMBER not in logged and STRANGER_UUID not in logged
    assert list(membership.offered.values()) == [
        Proposal("family", GROUP_ID, frozenset(PINNED + [STRANGER_UUID]))
    ]


def test_a_room_that_changes_again_is_announced_again(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    """The first notice — and any 👍 on it — describes a room that no longer exists."""
    ours, theirs = pair
    membership = _announced(config, ours)
    _apply_members(JOINED, ours, config, membership, {})  # same room: quiet
    two = _groups(
        *(_member(uuid) for uuid in PINNED),
        _member(STRANGER_UUID, STRANGER_NUMBER),
        _member("55555555-5555-4555-8555-555555555555"),
    )
    _apply_members(two, ours, config, membership, {})
    ours.shutdown(socket.SHUT_WR)
    sends = [request for request in _sent(theirs) if request.get("method") == "send"]
    assert len(sends) == 2
    assert membership.pending == {}, "a 👍 on the first notice must not pin the second room"


# --- The approval -------------------------------------------------------------------


def test_a_thumbs_up_from_the_owner_on_the_notice_approves_that_room(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    membership = _announced(config, pair[0])
    approved = approval(_thumbs(), config, membership)
    assert isinstance(approved, tuple)
    proposal, sender = approved
    assert proposal.members == frozenset(PINNED + [STRANGER_UUID])
    assert sender.name == "owner"


def test_a_skin_tone_is_the_same_thumb(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    membership = _announced(config, pair[0])
    assert isinstance(approval(_thumbs(emoji="\U0001f44d\U0001f3fd"), config, membership), tuple)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"isRemove": True}, "approval: not a reaction"),
        ({"emoji": "\U0001f44e"}, "approval: emoji"),
        ({"emoji": "\U0001f44d\u2764"}, "approval: emoji"),
    ],
)
def test_anything_but_a_thumbs_up_is_refused(
    config: Config,
    pair: tuple[socket.socket, socket.socket],
    change: dict[str, object],
    reason: str,
) -> None:
    membership = _announced(config, pair[0])
    assert approval(_thumbs(**change), config, membership) == reason


def test_a_reaction_to_anything_else_is_not_an_approval(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    """None, so it carries on to `decide` and is dropped as `no body` as before."""
    membership = _announced(config, pair[0])
    assert approval(_thumbs(NOTICE_TS + 1), config, membership) is None
    assert approval(envelope("message"), config, membership) is None


def test_someone_else_cannot_approve(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    membership = _announced(config, pair[0])
    for who in (MOM_UUID, STRANGER_UUID):
        forged = _thumbs()
        assert isinstance(forged, dict)
        forged["params"]["envelope"].update(source=who, sourceUuid=who)
        assert approval(forged, config, membership) == "approval: conversation"


def test_a_thumbs_up_inside_the_group_does_not_count(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    """Even from the owner: the room cannot approve itself."""
    membership = _announced(config, pair[0])
    in_group = _thumbs()
    assert isinstance(in_group, dict)
    in_group["params"]["envelope"]["dataMessage"]["groupInfo"] = {
        "groupId": GROUP_ID,
        "type": "DELIVER",
    }
    assert approval(in_group, config, membership) == "approval: conversation"


def test_a_room_that_moved_since_the_notice_is_refused(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    membership = _announced(config, pair[0])
    membership.live[GROUP_ID] = frozenset(PINNED)
    assert approval(_thumbs(), config, membership) == "approval: stale"


def test_an_approval_is_written_for_the_applier_and_nothing_else_changes(
    config: Config,
    config_path: Path,
    tmp_path: Path,
    pair: tuple[socket.socket, socket.socket],
    capsys: pytest.CaptureFixture[str],
) -> None:
    ours, theirs = pair
    membership = _announced(config, ours)
    approvals = tmp_path / "approvals"
    commands = tmp_path / "commands.jsonl"
    before = config_path.read_text(encoding="utf-8")

    raw = json.dumps(_thumbs()).encode()
    _handle(raw, ours, config, commands, tmp_path / "sent.jsonl", {}, {}, {}, membership, approvals)

    written = json.loads((approvals / "family.json").read_text(encoding="utf-8"))
    assert written == {
        "label": "family",
        "group": GROUP_ID,
        "members": sorted(PINNED + [STRANGER_UUID]),
        "approved_by": "owner",
        "notice": NOTICE_TS,
    }
    assert not commands.exists(), "an approval is not a command"
    assert config_path.read_text(encoding="utf-8") == before
    assert membership.pending == {}, "one 👍, one approval"
    logged = capsys.readouterr().err
    assert "approved membership: family (5 members) by owner" in logged
    assert STRANGER_UUID not in logged


# --- The applier --------------------------------------------------------------------


def _approval(members: list[str] | None = None, group: str = GROUP_ID) -> Approval:
    return Approval(
        label="family",
        group=group,
        members=frozenset(PINNED + [STRANGER_UUID] if members is None else members),
        approved_by="owner",
    )


def _daemon(
    members: list[str], numbers: dict[str, str] | None = None
) -> Callable[[Path], dict[str, dict[str, str | None] | None]]:
    def ask(_: Path) -> dict[str, dict[str, str | None] | None]:
        return {GROUP_ID: {uuid: (numbers or {}).get(uuid) for uuid in members}}

    return ask


class Restarts:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> None:
        self.count += 1


def _openclaw(tmp_path: Path, allowed: list[str]) -> Path:
    path = tmp_path / "openclaw.json"
    path.write_text(json.dumps({"channels": {"signal": {"groupAllowFrom": allowed}}}))
    return path


def test_repin_changes_one_line_and_keeps_every_comment(config_path: Path) -> None:
    text = "# the family room, pinned by hand\n" + config_path.read_text(encoding="utf-8")
    new = repin(text, "family", frozenset(PINNED + [STRANGER_UUID]))
    old_lines, new_lines = text.splitlines(), new.splitlines()
    changed = [index for index, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
    assert len(old_lines) == len(new_lines) and len(changed) == 1
    assert STRANGER_UUID in new_lines[changed[0]]
    assert new_lines[changed[0]].lstrip().startswith("members")


def test_repin_refuses_what_it_is_not_sure_of(config_path: Path) -> None:
    text = config_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        repin(text, "nobody", frozenset(PINNED))
    with pytest.raises(ValueError):
        twice = text + "[[signal.conversations]]" + text.split("[[signal.conversations]]")[2]
        repin(twice, "family", frozenset(PINNED))
    multiline = text.replace(
        f'members = ["{OWNER_UUID}", "{MOM_UUID}", "{DAD_UUID}", "{ASSISTANT_UUID}"]',
        f'members = [\n  "{OWNER_UUID}",\n]',
    )
    with pytest.raises(ValueError):
        repin(multiline, "family", frozenset(PINNED))


def test_an_approved_room_is_pinned_and_the_gate_restarted(
    config_path: Path, tmp_path: Path
) -> None:
    restarts = Restarts()
    message = apply(
        _approval(),
        config_path=config_path,
        openclaw=_openclaw(tmp_path, [f"uuid:{OWNER_UUID}"]),
        ask=_daemon(PINNED + [STRANGER_UUID], {STRANGER_UUID: STRANGER_NUMBER}),
        restart=restarts,
        owned=False,
    )
    assert load_config(config_path).by_label["family"].members == frozenset(
        PINNED + [STRANGER_UUID]
    )
    assert restarts.count == 1
    assert list(tmp_path.glob("config.toml.bak-pin-*")), "the old config is kept"
    assert message.startswith("family: pinned 5 members")
    assert f"Added: {STRANGER_NUMBER}" in message
    assert f"uuid:{STRANGER_UUID}, {STRANGER_NUMBER}" in message, "both forms, AGENTS.md"


def test_a_room_that_changed_again_is_not_pinned(config_path: Path, tmp_path: Path) -> None:
    """The gate's file is a request. The daemon, asked again, has the last word."""
    before = config_path.read_text(encoding="utf-8")
    restarts = Restarts()
    message = apply(
        _approval(),
        config_path=config_path,
        openclaw=_openclaw(tmp_path, []),
        ask=_daemon(PINNED + [STRANGER_UUID, "55555555-5555-4555-8555-555555555555"]),
        restart=restarts,
        owned=False,
    )
    assert "not pinned" in message
    assert config_path.read_text(encoding="utf-8") == before
    assert restarts.count == 0


@pytest.mark.parametrize(
    "bad",
    [
        Approval("family", "b3RoZXItZ3JvdXA=", frozenset(PINNED), "owner"),
        Approval("owner-1to1", OWNER_UUID, frozenset([OWNER_UUID]), "owner"),
        Approval("nobody", GROUP_ID, frozenset(PINNED), "owner"),
    ],
)
def test_an_approval_naming_anything_but_that_group_is_refused(
    config_path: Path, tmp_path: Path, bad: Approval
) -> None:
    before = config_path.read_text(encoding="utf-8")
    restarts = Restarts()
    message = apply(
        bad,
        config_path=config_path,
        openclaw=_openclaw(tmp_path, []),
        ask=_daemon(list(bad.members)),
        restart=restarts,
        owned=False,
    )
    assert "not pinned" in message
    assert config_path.read_text(encoding="utf-8") == before
    assert restarts.count == 0


def test_a_commander_already_allowed_is_not_reported(tmp_path: Path) -> None:
    allowed = _openclaw(tmp_path, [f"uuid:{STRANGER_UUID}", STRANGER_NUMBER])
    assert not_commanders(allowed, [STRANGER_UUID], {STRANGER_UUID: STRANGER_NUMBER}) == []
    assert not_commanders(tmp_path / "missing.json", [STRANGER_UUID], {}) is None


def test_a_malformed_approval_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "family.json"
    path.write_text('{"label": "family", "members": "everyone"}')
    assert read_approval(path) == "malformed"
    link = tmp_path / "link.json"
    link.symlink_to(path)
    assert read_approval(link) == "unreadable"


def test_the_result_reaches_the_owner_through_the_gates_own_outbox(
    config_path: Path, tmp_path: Path
) -> None:
    outbox = tmp_path / "outbox"
    assert tell_owner(config_path, outbox, "family: pinned 5 members", owned=False)
    entries = [path for path in (outbox / "owner").iterdir() if not path.name.startswith(".")]
    assert len(entries) == 1
    assert _read_entry(entries[0]) == ("self", "family: pinned 5 members")


def test_every_approval_file_is_consumed_even_a_bad_one(
    config_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approvals = tmp_path / "approvals"
    approvals.mkdir()
    (approvals / "family.json").write_text("not json")
    monkeypatch.setattr(approve, "APPROVALS", approvals)
    monkeypatch.setattr(approve, "OUTBOX", tmp_path / "outbox")
    assert approve.main([str(config_path)]) == 0
    assert list(approvals.iterdir()) == []
    [entry] = list((tmp_path / "outbox" / "owner").glob("*.json"))
    assert "refused" in entry.read_text(encoding="utf-8")
