# hearth

A family assistant on a Raspberry Pi 5, controlled over **Signal**. Several isolated agents
run on [OpenClaw](https://docs.openclaw.ai): one for me, one for the family group, one that
works on this repo, and room agents for single jobs (next: `cinema`, which plays films on the
projector). WhatsApp group chats are a **read-only** source of context.

It never writes to WhatsApp.

*Formerly `whatsapp-pi-agent`, renamed 2026-12-12 (NVB-108). The old GitHub URL redirects
here. Internal names still use the `wpa` prefix (systemd units, `/opt/wpa`, the `wpa` MCP
server). Renaming those is a separate, optional migration (NVB-111).*

## Status

Running on the Pi.

- **WhatsApp read path:** the Waydroid spike passed on 2026-08-10. WhatsApp runs as a companion
  device, and the unprivileged reader turns `msgstore.db` into JSON with no tools and no network.
- **Signal control path:** signal-cli daemon. `wpa-gate` decides which rooms and senders count.
  OpenClaw owns the channel, approvals (👍/👎) and the agents (ADR 0011).
- **Agents:** `owner`, `family`, `builder` and `qualety` on OpenClaw's built-in runtime with xAI
  OAuth, each with its own workspace and auth profile, under sandboxes (ADR 0012). Tool
  credentials live in per-agent MCP servers (ADR 0013).
- **Self-maintenance:** `builder` opens PRs against this repo. `wpa__deploy` puts `main` on the
  box behind an approval.

## What's next

Each of these has a spec and an issue and can be picked up on its own:

| Work | Spec | Issue |
|---|---|---|
| Upgrade OpenClaw from 2026.7.1-2 to current stable | [docs/specs/openclaw-upgrade.md](docs/specs/openclaw-upgrade.md) | NVB-109 |
| `cinema` agent for [pi-cinema](https://github.com/NavehBrenner/pi-cinema) (after the upgrade) | [docs/specs/cinema-agent.md](docs/specs/cinema-agent.md) | NVB-110 |
| Per-sender group tool policy (after the upgrade) | — | NVB-21 |
| Internal `wpa` → `hearth` rename (optional, last) | — | NVB-111 |

Issues live in Linear (project **Hearth**, team NVB). See [AGENTS.md](AGENTS.md) for how work
starts: plan first, move the issue to In Progress, branch off its `gitBranchName`.

## Shape of it

```
phone (primary)  ──companion link──▶  WhatsApp in Waydroid on the Pi
                                              │
                                     msgstore.db (plain SQLite)
                                              │
                                       unprivileged reader  ── JSON ──┐
                                       (no tools, no net)             │
                                                                      ▼
 family ◀── Signal (signal-cli) ──▶ wpa-gate ──▶ OpenClaw gateway ── agents ──▶ Gmail draft
                                                  (per-agent sandbox,           Calendar
                                                   per-agent MCP servers)        web, repo, …
```

The reader sees untrusted WhatsApp content and has no capabilities. Agents have
capabilities and are only triggered from allowlisted Signal rooms and senders.

Full design: [`docs/architecture.md`](docs/architecture.md).
Why it's shaped that way: [`docs/threat-model.md`](docs/threat-model.md),
[`docs/detection-model.md`](docs/detection-model.md) and [`docs/decisions/`](docs/decisions/).
Open questions and hardware findings: [`docs/OPEN-QUESTIONS.md`](docs/OPEN-QUESTIONS.md).

## Runbooks

On the Pi (64-bit Pi OS, Pi 5, 8GB), in order:

| Runbook | What |
|---|---|
| [01-pi-base-setup](docs/runbooks/01-pi-base-setup.md) | OS, storage, ssh, unattended upgrades |
| [02-waydroid-whatsapp](docs/runbooks/02-waydroid-whatsapp.md) | Waydroid + WhatsApp + companion link |
| [03-signal-cli](docs/runbooks/03-signal-cli.md) | Dedicated number, signal-cli daemon |
| [04-agent-deploy](docs/runbooks/04-agent-deploy.md) | Agent processes + systemd |
| [05-opencode-ci-token](docs/runbooks/05-opencode-ci-token.md) | CI token for the builder |
| [06-the-project-room](docs/runbooks/06-the-project-room.md) | The builder's project room |
| [07-wpa-deploy](docs/runbooks/07-wpa-deploy.md) | `wpa__deploy`: approval-gated deploy of `main` |

Day-to-day deploys: `deploy/install.sh`, as described in [AGENTS.md](AGENTS.md).

## Contributing

Conventions, invariants and CI setup: [AGENTS.md](AGENTS.md).
What changed and what we learned on hardware: [CHANGELOG.md](CHANGELOG.md).

## Prior art

- [`B16f00t/whapa`](https://github.com/B16f00t/whapa) — WhatsApp forensics toolkit, msgstore parsing.
- [`andreas-mausch/whatsapp-viewer`](https://github.com/andreas-mausch/whatsapp-viewer) — has the msgstore schema committed as SQL, useful for pinning.
