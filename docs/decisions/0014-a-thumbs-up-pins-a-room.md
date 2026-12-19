# 0014 — A 👍 on a drift notice pins a room, and the gate still changes nothing

**Status:** Accepted 2026-12-18. Not yet verified on hardware end to end — see
"Verification" below.

**Amends:** [0008](0008-authority-is-a-conversation-sender-pair.md) (adds an authority
path that is not a command), [0011](0011-openclaw-owns-the-channel-the-gate-owns-the-room.md)
(the gate still owns the room; it now asks the owner about it in a way they can answer)

## Context

Group membership is pinned. When the live member set differs from the pinned one, the
gate refuses the room in both directions and tells the `notify` conversation:

> family: membership changed, commands from it are refused

That notice named nobody. To clear it, the owner had to SSH to the Pi, run
`pin-group.py`, find out who the difference was, edit `/opt/wpa/config/config.toml` by
hand, run `--check` and restart the gate. On 2026-12-18, adding one family member to
the family room took exactly that sitting. Each step is easy, and doing them over SSH on
a phone is not.

The owner asked for the obvious thing: name who arrived, and let a 👍 on the notice
pin the room.

## Decision

**The notice names the difference, and a 👍 from the owner on that exact notice pins
the room exactly as it described it.**

Two processes, because the [ADR 0006](0006-two-process-privilege-split.md) split applies:

1. **The gate (unprivileged)** works out who was added and who left from the
   `listGroups` reply it already reads, and puts that in the notice, with a phone
   number where the person shares one. The notice goes only to the owner's
   conversation; numbers and ids never go to journald (threat model R4). When the
   daemon answers the send, the gate keeps that notice's timestamp alongside the exact
   member set it showed.

   A reaction counts as approval only when **all** of these hold. Each one is a hard
   refusal:
   - it is a reaction, and `isRemove` is exactly `false`: removing a reaction never
     counts;
   - it is 👍, a skin tone allowed, and nothing else;
   - its `targetSentTimestamp` is a notice this process sent and still holds (ADR 0008:
     an approval names what it approves, never "the latest prompt");
   - it arrived in the `notify` conversation, outside any group, from a sender listed
     there. That is the same (conversation, sender) check `decide` makes, so the room
     cannot approve itself;
   - the live room still equals the set that notice described. When the room changes
     again, a new notice goes out and the old one stops being approvable.

   On approval the gate writes `/var/lib/wpa-gate/approvals/<label>.json` and nothing
   else. It still cannot write its own config, and that does not change.

2. **`gate.approve` (root, `wpa-pin-approved.path`)** treats that file as a
   **request, not an authority**. It re-derives everything before it changes anything:
   - the label is a group conversation in the live config, with that group id;
   - it asks signal-cli again, itself, and the live set must equal the approved set;
   - the rewritten config loads, and differs from the old one in that room's `members`
     and nowhere else.

   Then it backs up the config, installs it as `root:wpa-config 0640`, restarts the gate,
   and reports to the owner through the gate's outbox. A refusal is reported the same
   way. The file is consumed either way, so a bad request cannot become a retry loop.

## What it deliberately does not do

- **It does not touch `groupAllowFrom`.** Pinning a room is about who may *read* what
  the assistant says there. `groupAllowFrom` decides who may *command* it, in every
  allowlisted group at once. Those are two grants, and a 👍 on the first must not
  quietly be the second. The confirmation says when a newly pinned member is missing
  from it, in both forms where they share a number (AGENTS.md, "two allowlists guard
  Signal").
- **It does not make the assistant a group admin.** Removing a member needs admin, and
  an admin assistant can be made to reshape the room by anything that reaches
  signal-cli, which includes the OpenClaw gateway. A 👎 asks for removal (see the
  amendment below), but whether that can happen stays the owner's choice in Signal.
- **Pending notices live in memory only.** A gate restart re-reads the groups and
  announces again, so a lost proposal costs one more notice, not a stale approval.

## What changes about the threat model

Before, widening a room's pinned membership needed shell access to the Pi. Now it also
follows from **the owner's Signal account reacting to one specific message**. Whoever
controls the owner's account could already command the `owner` agent, which holds more
than this, so the new path adds no principal. What it adds is a mechanism. Its narrowing
is that the reaction can only say yes to a set the daemon itself reported, and the
applier checks that against the daemon again.

The gate gains no privilege. The applier is root, and parses a file only the gate can
write (`/var/lib/wpa-gate` is `wpa-gate 0700`), with every field re-checked against the
config and the daemon.

## Amendment 2026-12-19 — a 👎 asks for whoever was added to be removed

The owner asked for the "no" answer to be as quick as the "yes". So a 👎 on the same
notice is accepted under **exactly** the conditions above. Only the emoji differs, and
the request file carries `"action": "remove"`. When a notice names someone as added, it
says so: "React 👎 to remove the people added".

`gate.approve` treats it as a request too. It asks signal-cli itself for the group's
members and admins, and:

- removes nobody unless the live set still equals the one the notice showed;
- removes only people in that set who are **not pinned**, and never a sender of the
  `notify` conversation (the owner) or the assistant itself;
- removes nobody unless the assistant is an admin of the group. The daemon has no "who
  am I" call (`listAccounts` is not available in single-account mode), so it recognises
  itself by `ASSISTANT_NUMBER` from `/etc/wpa-signal.env`, matched against the admin
  entries and the roster;
- otherwise removes with `updateGroup` (`removeMember`), lists the group again, and says
  whether the room is back to its pinned members.

When the assistant is not an admin, which is the default, the reply names the people
and says to remove them in Signal. Once they are gone, the gate clears the refusal on
its own, because the live set equals the pinned one again.

This does not change the threat model above. The gate gains nothing. The new authority
is one that exists only if the owner makes the assistant an admin in Signal, and that
choice, not this code, is what widens what signal-cli can do to the room.

## Verification

- `tests/test_membership_approval.py`: the notice text, every refusal above, the
  approval file, the applier's re-check, its one-line rewrite, and that every request
  file is consumed.
- **Still to do on hardware:** a real add to the family room, the named notice
  arriving, a 👍 on it, the gate coming back with the new member count, and the
  confirmation arriving. Record the result in the changelog.
- **👎, verified read-only on hardware (2026-12-19):** signal-cli 0.14.7 reports
  `admins` as `[{number, uuid}]` and flags members `isAdmin`; the family room's only
  admin is the owner. **Still to do:** a real add, a 👎, and the "not an admin" reply
  arriving. The removal itself is tested against a fake daemon only, and is verifiable
  on hardware only if the assistant is made an admin.
