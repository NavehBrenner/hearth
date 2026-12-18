"""Pin a group's membership after the owner approved it with a 👍 (ADR 0014).

The gate notices drift and records the owner's approval, but it cannot act on it:
it is the process that parses attacker-shaped JSON, so it runs unprivileged, with
`ProtectSystem=strict` and no write access to its own config. This is the other
half. It runs as root, from `wpa-pin-approved.path`, whenever an approval file
appears under `/var/lib/wpa-gate/approvals/`.

**The approval file is a request, not an authority.** Everything in it is re-derived
before anything changes:

1. the label must name a group conversation in the live config, with that group id;
2. the daemon is asked again, by this process, who is in the group — and the answer
   must equal the approved set exactly, so nobody who arrived after the owner read
   the notice is ever pinned;
3. the rewritten config must load, and must differ from the old one in that one
   room's `members` and nowhere else.

Then it does what was done by hand before this existed: back up, install the config
as `root:wpa-config 0640`, restart the gate, and tell the owner through the gate's
own outbox. A refusal is reported the same way. Either way the approval file is
consumed, so a bad request cannot become a retry loop.

`groupAllowFrom` in `openclaw.json` is **not** touched. It is a separate grant — who
may command the assistant in *any* allowlisted group — and widening it stays a human
decision. The confirmation says when a newly pinned member is not in it.

Logs carry labels and counts, never identifiers or numbers (threat model R4). The
message to the owner may name them; it goes to the owner's own conversation.

Run by hand (as root):

    python3 -m gate.approve
"""

from __future__ import annotations

import dataclasses
import grp
import json
import os
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gate.signal import (
    DEFAULT_CONFIG,
    MAX_ENTRY_BYTES,
    Config,
    _field,
    _live,
    load_config,
)

APPROVALS = Path("/var/lib/wpa-gate/approvals")
OUTBOX = Path("/var/lib/wpa-gate/outbox")
OPENCLAW = Path("/var/lib/openclaw/.openclaw/openclaw.json")
GATE_UNIT = "wpa-gate.service"
GATE_USER = "wpa-gate"
CONFIG_GROUP = "wpa-config"
LIST_TIMEOUT_SECONDS = 30.0

CONVERSATION_HEADER = re.compile(r"^\s*\[\[signal\.conversations\]\]\s*(#.*)?$")
ANY_HEADER = re.compile(r"^\s*\[")
SENDERS_HEADER = re.compile(r"^\s*\[\[signal\.conversations\.senders\]\]\s*(#.*)?$")
MEMBERS_LINE = re.compile(r"^(\s*members\s*=\s*)\[[^\]]*\](.*)$")

Roster = dict[str, str | None]


@dataclass(frozen=True)
class Approval:
    label: str
    group: str
    members: frozenset[str]
    approved_by: str


def _log(message: str) -> None:
    print(f"wpa-pin-approved: {message}", file=sys.stderr, flush=True)


def read_approval(path: Path) -> Approval | str:
    """One approval file, or why it was refused. Never follows a link, never blocks."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return "unreadable"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ENTRY_BYTES:
            return "malformed"
        raw = os.read(fd, MAX_ENTRY_BYTES)
    finally:
        os.close(fd)
    try:
        entry: object = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return "malformed"
    label = _field(entry, "label")
    group = _field(entry, "group")
    members = _field(entry, "members")
    approved_by = _field(entry, "approved_by")
    if not (
        isinstance(label, str)
        and isinstance(group, str)
        and isinstance(approved_by, str)
        and isinstance(members, list)
        and members
        and all(isinstance(member, str) for member in members)
    ):
        return "malformed"
    return Approval(
        label=label,
        group=group,
        members=frozenset(member for member in members if isinstance(member, str)),
        approved_by=approved_by,
    )


def ask_daemon(socket_path: Path) -> dict[str, Roster | None]:
    """`listGroups`, asked by this process rather than taken from the gate's word."""
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(LIST_TIMEOUT_SECONDS)
    deadline = time.monotonic() + LIST_TIMEOUT_SECONDS
    try:
        conn.connect(str(socket_path))
        conn.sendall(b'{"jsonrpc":"2.0","id":"pin-approved","method":"listGroups"}\n')
        for line in conn.makefile("rb"):
            if time.monotonic() > deadline:
                break
            try:
                reply: object = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if _field(reply, "id") == "pin-approved":
                return _live(reply)  # the daemon broadcasts inbound traffic too
    finally:
        conn.close()
    return {}


def repin(text: str, label: str, members: frozenset[str]) -> str:
    """The config text with one room's `members` line replaced, or ValueError.

    A line edit rather than a TOML round trip, because the stdlib only reads TOML and
    because the comments in this file are most of its value. It refuses anything it
    is not certain about: no such room, two such rooms, or a `members` that is not a
    single line.
    """
    lines = text.splitlines(keepends=True)
    label_line = re.compile(r'^\s*label\s*=\s*"' + re.escape(label) + r'"\s*(#.*)?$')
    blocks: list[tuple[int, int]] = []
    start: int | None = None
    for index, line in enumerate(lines):
        if CONVERSATION_HEADER.match(line):
            if start is not None:
                blocks.append((start, index))
            start = index
        elif start is not None and ANY_HEADER.match(line) and not SENDERS_HEADER.match(line):
            blocks.append((start, index))
            start = None
    if start is not None:
        blocks.append((start, len(lines)))

    matching = [
        (first, last)
        for first, last in blocks
        if any(label_line.match(line) for line in lines[first:last])
    ]
    if len(matching) != 1:
        raise ValueError(f"expected one conversation labelled {label}, found {len(matching)}")
    first, last = matching[0]
    # Only the conversation's own keys, which come before its first senders table.
    own_end = next(
        (index for index in range(first + 1, last) if SENDERS_HEADER.match(lines[index])), last
    )
    found = [index for index in range(first, own_end) if MEMBERS_LINE.match(lines[index])]
    if len(found) != 1:
        raise ValueError(f"expected one single-line members in {label}, found {len(found)}")
    index = found[0]
    matched = MEMBERS_LINE.match(lines[index])
    assert matched is not None
    ending = "\n" if lines[index].endswith("\n") else ""
    rest = matched.group(2).rstrip("\n")
    listed = ", ".join(f'"{member}"' for member in sorted(members))
    lines[index] = f"{matched.group(1)}[{listed}]{rest}{ending}"
    return "".join(lines)


def same_except(old: Config, new: Config, label: str) -> bool:
    """Whether `new` is `old` with one room's members changed, and nothing else."""
    if old.by_label.keys() != new.by_label.keys():
        return False
    if (old.profiles, old.agents, old.notify, old.socket) != (
        new.profiles,
        new.agents,
        new.notify,
        new.socket,
    ):
        return False
    for name, before in old.by_label.items():
        after = new.by_label[name]
        if name == label:
            before = dataclasses.replace(before, members=frozenset())
            after = dataclasses.replace(after, members=frozenset())
        if before != after:
            return False
    return True


def not_commanders(openclaw: Path, added: list[str], roster: Roster) -> list[str] | None:
    """Added members missing from `groupAllowFrom`, or None if it cannot be read.

    Both forms are needed for anyone who shares their number, because the channel
    keys on the number first (AGENTS.md, "two allowlists guard Signal").
    """
    try:
        parsed: object = json.loads(openclaw.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    allowed = _field(parsed, "channels", "signal", "groupAllowFrom")
    if not isinstance(allowed, list):
        allowed = []
    missing: list[str] = []
    for member in added:
        number = roster.get(member)
        wanted = [f"uuid:{member}"] + ([number] if number else [])
        lacking = [form for form in wanted if form not in allowed]
        if lacking:
            missing.append(f"{number or member} (needs {', '.join(lacking)})")
    return missing


def _install(text: str, live: Path, *, owned: bool) -> Path:
    """Back up the live config, then replace it atomically. Returns the backup."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = live.with_name(f"{live.name}.bak-pin-{stamp}")
    shutil.copy2(live, backup)
    staging = live.with_name(f".{live.name}.pin-tmp")
    staging.write_text(text, encoding="utf-8")
    os.chmod(staging, 0o640)
    if owned:
        gid = grp.getgrnam(CONFIG_GROUP).gr_gid
        os.chown(staging, 0, gid)
        os.chown(backup, 0, gid)
    os.replace(staging, live)
    return backup


def apply(
    approval: Approval,
    *,
    config_path: Path,
    openclaw: Path,
    ask: Callable[[Path], dict[str, Roster | None]],
    restart: Callable[[], None],
    owned: bool,
) -> str:
    """Pin one approved room. Returns the message for the owner; raises nothing."""
    label = approval.label
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as exc:
        _log(f"{label}: live config does not load")
        return f"{label}: not pinned — the live config does not load ({exc})."
    conversation = config.by_label.get(label)
    if conversation is None or not conversation.is_group or conversation.id != approval.group:
        _log(f"{label}: approval names no such group")
        return f"{label}: not pinned — the approval does not name a group in the config."
    if conversation.members == approval.members:
        _log(f"{label}: already pinned")
        return f"{label}: already pinned with {len(approval.members)} members, nothing to do."

    try:
        rosters = ask(config.socket)
    except OSError:
        _log(f"{label}: daemon did not answer")
        return f"{label}: not pinned — signal-cli did not answer, so the room could not be re-checked."
    roster = rosters.get(approval.group)
    if roster is None or frozenset(roster) != approval.members:
        _log(f"{label}: room changed since the notice")
        return (
            f"{label}: not pinned — the group changed again after that notice. "
            f"Wait for the new notice and react to that one."
        )

    try:
        text = repin(config_path.read_text(encoding="utf-8"), label, approval.members)
    except (OSError, ValueError) as exc:
        _log(f"{label}: config could not be rewritten")
        return f"{label}: not pinned — {exc}."
    candidate = config_path.with_name(f".{config_path.name}.pin-check")
    try:
        candidate.write_text(text, encoding="utf-8")
        rewritten = load_config(candidate)
    except (OSError, ValueError) as exc:
        _log(f"{label}: rewritten config does not load")
        return f"{label}: not pinned — the rewritten config does not load ({exc})."
    finally:
        candidate.unlink(missing_ok=True)
    if rewritten.by_label[label].members != approval.members or not same_except(
        config, rewritten, label
    ):
        _log(f"{label}: rewrite changed more than one room's members")
        return f"{label}: not pinned — the rewrite would have changed more than the member list."

    try:
        _install(text, config_path, owned=owned)
    except (OSError, KeyError) as exc:
        _log(f"{label}: install failed")
        return f"{label}: not pinned — installing the config failed ({exc})."
    try:
        restart()
    except (OSError, subprocess.CalledProcessError):
        _log(f"{label}: pinned, but the gate did not restart")
        return f"{label}: pinned, but restarting the gate failed — run `sudo systemctl restart {GATE_UNIT}`."
    _log(f"{label}: pinned {len(approval.members)} members, approved by {approval.approved_by}")

    added = sorted(approval.members - conversation.members)
    removed = sorted(conversation.members - approval.members)
    lines = [f"{label}: pinned {len(approval.members)} members, the room works again."]
    lines.extend(f"Added: {roster[member] or member}" for member in added)
    lines.extend(f"Removed: {member}" for member in removed)
    missing = not_commanders(openclaw, added, roster)
    if missing is None:
        lines.append("Could not read openclaw.json to check who may command the assistant.")
    elif missing:
        lines.append(
            "Still not allowed to command the assistant in groups (groupAllowFrom in "
            "openclaw.json, a separate grant): " + "; ".join(missing)
        )
    return "\n".join(lines)


def tell_owner(config_path: Path, outbox: Path, message: str, *, owned: bool) -> bool:
    """Queue a message to the `notify` conversation through the gate's outbox."""
    try:
        config = load_config(config_path)
    except (OSError, ValueError):
        return False
    if config.notify is None:
        return False
    agent = config.by_label[config.notify].agent
    directory = outbox / agent
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-pin"
    staging = directory / f".{name}.json"
    staging.write_text(json.dumps({"to": "self", "text": message}) + "\n", encoding="utf-8")
    os.chmod(staging, 0o600)
    if owned:
        user = pwd.getpwnam(GATE_USER)
        os.chown(staging, user.pw_uid, user.pw_gid)
    os.replace(staging, directory / f"{name}.json")
    return True


def _restart_gate() -> None:
    subprocess.run(["systemctl", "restart", GATE_UNIT], check=True, timeout=60)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    config_path = Path(args[0]) if args else DEFAULT_CONFIG
    owned = os.geteuid() == 0
    for path in sorted(APPROVALS.glob("*.json")):
        if path.name.startswith("."):
            continue
        parsed = read_approval(path)
        path.unlink(missing_ok=True)  # consumed either way: never a retry loop
        if isinstance(parsed, str):
            _log(f"refused approval file: {parsed}")
            message = f"A membership approval was refused: the request file was {parsed}."
        else:
            message = apply(
                parsed,
                config_path=config_path,
                openclaw=OPENCLAW,
                ask=ask_daemon,
                restart=_restart_gate,
                owned=owned,
            )
        if not tell_owner(config_path, OUTBOX, message, owned=owned):
            _log("could not queue the result for the owner")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
