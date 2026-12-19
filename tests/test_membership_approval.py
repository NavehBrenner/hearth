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
from gate.approve import (
    Approval,
    GroupState,
    apply,
    assistant_number,
    not_commanders,
    read_approval,
    remove,
    repin,
    tell_owner,
)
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
    assert "React \U0001f44e to remove the people added." in text


def test_a_notice_with_only_departures_offers_no_removal(config: Config) -> None:
    roster: dict[str, str | None] = {uuid: None for uuid in PINNED if uuid != DAD_UUID}
    text, _ = notice(config.by_label["family"], roster)
    assert "\U0001f44e" not in text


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
    proposal, sender, action = approved
    assert action == "pin"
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
        ({"emoji": "\U0001f44d\u2764"}, "approval: emoji"),
        ({"emoji": "\U0001f44e\u2764"}, "approval: emoji"),
        ({"emoji": "\u2764"}, "approval: emoji"),
        ({"emoji": "\U0001f44e", "isRemove": True}, "approval: not a reaction"),
    ],
)
def test_anything_but_a_thumb_is_refused(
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
        "action": "pin",
    }
    assert not commands.exists(), "an approval is not a command"
    assert config_path.read_text(encoding="utf-8") == before
    assert membership.pending == {}, "one 👍, one approval"
    logged = capsys.readouterr().err
    assert "approved membership: family (5 members) by owner" in logged
    assert STRANGER_UUID not in logged


@pytest.mark.parametrize("emoji", ["\U0001f44e", "\U0001f44e\U0001f3fe"])
def test_a_thumbs_down_from_the_owner_asks_for_removal(
    config: Config, pair: tuple[socket.socket, socket.socket], emoji: str
) -> None:
    membership = _announced(config, pair[0])
    approved = approval(_thumbs(emoji=emoji), config, membership)
    assert isinstance(approved, tuple)
    proposal, sender, action = approved
    assert action == "remove"
    assert proposal.members == frozenset(PINNED + [STRANGER_UUID])
    assert sender.name == "owner"


def test_a_thumbs_down_passes_the_same_checks_as_a_thumbs_up(
    config: Config, pair: tuple[socket.socket, socket.socket]
) -> None:
    membership = _announced(config, pair[0])
    in_group = _thumbs(emoji="\U0001f44e")
    assert isinstance(in_group, dict)
    in_group["params"]["envelope"]["dataMessage"]["groupInfo"] = {"groupId": GROUP_ID}
    assert approval(in_group, config, membership) == "approval: conversation"
    forged = _thumbs(emoji="\U0001f44e")
    assert isinstance(forged, dict)
    forged["params"]["envelope"]["sourceUuid"] = STRANGER_UUID
    forged["params"]["envelope"]["sourceNumber"] = STRANGER_NUMBER
    forged["params"]["envelope"]["source"] = STRANGER_NUMBER
    assert approval(forged, config, membership) == "approval: conversation"
    membership.live[GROUP_ID] = frozenset(PINNED)
    assert approval(_thumbs(emoji="\U0001f44e"), config, membership) == "approval: stale"


def test_a_removal_request_is_written_and_logged_without_names(
    config: Config,
    tmp_path: Path,
    pair: tuple[socket.socket, socket.socket],
    capsys: pytest.CaptureFixture[str],
) -> None:
    ours, _ = pair
    membership = _announced(config, ours)
    approvals = tmp_path / "approvals"
    raw = json.dumps(_thumbs(emoji="\U0001f44e")).encode()
    _handle(raw, ours, config, tmp_path / "c.jsonl", tmp_path / "s.jsonl", {}, {}, {},
            membership, approvals)
    written = json.loads((approvals / "family.json").read_text(encoding="utf-8"))
    assert written["action"] == "remove"
    assert membership.pending == {}
    logged = capsys.readouterr().err
    assert "removal requested: family by owner" in logged
    assert STRANGER_UUID not in logged and STRANGER_NUMBER not in logged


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


# --- The applier, on a thumbs-down ---------------------------------------------------

ASSISTANT_NUMBER = "+15555550100"


class Group:
    """A fake daemon for one group: what listGroups says, and what updateGroup did."""

    def __init__(
        self, members: list[str], admins: list[str], *, failure: str | None = None
    ) -> None:
        self.members = list(members)
        self.admins = frozenset(admins)
        self.failure = failure
        self.evicted: list[list[str]] = []

    def inspect(self, _: Path, group: str) -> GroupState | None:
        if group != GROUP_ID:
            return None
        numbers = {STRANGER_UUID: STRANGER_NUMBER, ASSISTANT_UUID: ASSISTANT_NUMBER}
        return GroupState(
            roster={uuid: numbers.get(uuid) for uuid in self.members}, admins=self.admins
        )

    def evict(self, _: Path, group: str, members: list[str]) -> str | None:
        assert group == GROUP_ID
        self.evicted.append(members)
        if self.failure is not None:
            return self.failure
        self.members = [uuid for uuid in self.members if uuid not in members]
        return None


def _rejection(members: list[str] | None = None) -> Approval:
    return Approval(
        label="family",
        group=GROUP_ID,
        members=frozenset(PINNED + [STRANGER_UUID] if members is None else members),
        approved_by="owner",
        action="remove",
    )


def _remove(config_path: Path, group: Group, rejection: Approval | None = None,
            assistant: str | None = ASSISTANT_NUMBER) -> str:
    return remove(
        rejection or _rejection(),
        config_path=config_path,
        inspect=group.inspect,
        evict=group.evict,
        assistant=assistant,
    )


def test_not_an_admin_says_so_and_removes_nobody(
    config_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    group = Group(PINNED + [STRANGER_UUID], admins=[OWNER_UUID])
    message = _remove(config_path, group)
    assert group.evicted == []
    assert message.startswith("family: I am not an admin of this group, so I cannot remove")
    assert f"{STRANGER_NUMBER} ({STRANGER_UUID})" in message
    assert "Remove them in Signal yourself" in message
    assert "4 pinned members" in message
    logged = capsys.readouterr().err
    assert STRANGER_UUID not in logged and STRANGER_NUMBER not in logged


@pytest.mark.parametrize("admin", [ASSISTANT_UUID, ASSISTANT_NUMBER])
def test_an_admin_removes_only_who_was_added_and_the_room_works_again(
    config_path: Path, admin: str
) -> None:
    group = Group(PINNED + [STRANGER_UUID], admins=[OWNER_UUID, admin])
    message = _remove(config_path, group)
    assert group.evicted == [[STRANGER_UUID]]
    assert message == f"family: removed {STRANGER_NUMBER} ({STRANGER_UUID}), the room works again."


def test_a_failed_removal_is_reported(config_path: Path) -> None:
    group = Group(PINNED + [STRANGER_UUID], admins=[ASSISTANT_UUID], failure="not permitted")
    message = _remove(config_path, group)
    assert "failed (not permitted)" in message
    assert "Remove them in Signal yourself" in message


def test_a_room_still_different_after_removal_stays_blocked(config_path: Path) -> None:
    """Someone pinned also left: removing the newcomer does not make it the pinned room."""
    present = [uuid for uuid in PINNED if uuid != DAD_UUID] + [STRANGER_UUID]
    group = Group(present, admins=[ASSISTANT_UUID])
    message = _remove(config_path, group, _rejection(present))
    assert group.evicted == [[STRANGER_UUID]]
    assert "stays blocked" in message


def test_nobody_pinned_the_owner_or_the_assistant_is_ever_removed(config_path: Path) -> None:
    group = Group(PINNED, admins=[ASSISTANT_UUID])
    message = _remove(config_path, group, _rejection(PINNED))
    assert group.evicted == []
    assert message.startswith("family: nobody to remove")


def test_a_departure_only_notice_has_nobody_to_remove(config_path: Path) -> None:
    present = [uuid for uuid in PINNED if uuid != DAD_UUID]
    group = Group(present, admins=[ASSISTANT_UUID])
    message = _remove(config_path, group, _rejection(present))
    assert group.evicted == []
    assert "nobody to remove" in message


def test_a_room_that_changed_since_the_notice_removes_nobody(config_path: Path) -> None:
    group = Group(PINNED + [STRANGER_UUID, "55555555-5555-4555-8555-555555555555"],
                  admins=[ASSISTANT_UUID])
    message = _remove(config_path, group)
    assert group.evicted == []
    assert "changed again" in message


def test_without_its_own_number_it_cannot_tell_and_removes_nobody(config_path: Path) -> None:
    group = Group(PINNED + [STRANGER_UUID], admins=[ASSISTANT_UUID])
    message = _remove(config_path, group, assistant=None)
    assert group.evicted == []
    assert "could not tell whether I am an admin" in message


def test_the_assistant_number_is_read_from_the_signal_env(tmp_path: Path) -> None:
    env = tmp_path / "wpa-signal.env"
    env.write_text("# comment\nASSISTANT_NUMBER=\"+15555550100\"\nOTHER=x\n")
    assert assistant_number(env) == "+15555550100"
    assert assistant_number(tmp_path / "missing.env") is None


def test_an_action_that_is_neither_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "family.json"
    entry = {"label": "family", "group": GROUP_ID, "members": PINNED, "approved_by": "owner"}
    path.write_text(json.dumps({**entry, "action": "ban"}))
    assert read_approval(path) == "malformed"
    path.write_text(json.dumps(entry))
    parsed = read_approval(path)
    assert isinstance(parsed, Approval) and parsed.action == "pin"
    path.write_text(json.dumps({**entry, "action": "remove"}))
    parsed = read_approval(path)
    assert isinstance(parsed, Approval) and parsed.action == "remove"


def test_admins_are_read_from_both_places_the_daemon_puts_them() -> None:
    reply = {
        "jsonrpc": "2.0",
        "id": "remove-check",
        "result": [
            {
                "id": GROUP_ID,
                "isMember": True,
                "members": [
                    {"uuid": OWNER_UUID, "number": None, "isAdmin": False},
                    {"uuid": ASSISTANT_UUID, "number": ASSISTANT_NUMBER, "isAdmin": True},
                ],
                "admins": [{"uuid": OWNER_UUID, "number": "+15555550111"}],
            }
        ],
    }
    assert approve._admins(reply["result"][0]) == frozenset(
        {OWNER_UUID, "+15555550111", ASSISTANT_UUID, ASSISTANT_NUMBER}
    )
