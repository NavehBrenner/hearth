# Spec — upgrade OpenClaw from 2026.7.1-2

**Issue:** [NVB-109](https://linear.app/naveh-brenner/issue/NVB-109) · **Status:** ready to pick up · **Written:** 2026-12-12

This is the plan for moving the Pi off `openclaw@2026.7.1-2` + `@openclaw/signal@2026.7.1`.
It builds on the August attempt that was rolled back the same day
([Q6](../OPEN-QUESTIONS.md), [ADR 0011](../decisions/0011-openclaw-owns-the-channel-the-gate-owns-the-room.md),
[NVB-21](https://linear.app/naveh-brenner/issue/NVB-21)). Read those first. Everything they
learned on hardware still applies except the one blocker that no longer exists.

## 1. Why now

**The blocker is gone.** August's rollback happened because `2026.8.1-beta.1` removed
`agents.defaults.cliBackends`, the only control over the Claude CLI's native `Bash`.
[ADR 0012](../decisions/0012-the-runtime-is-the-one-the-sandbox-can-reach.md) and NVB-23 then
moved every agent to OpenClaw's **built-in runtime** with xAI OAuth. There is no CLI backend
left to floor, so that removal no longer matters. NVB-21 already notes this.

**Five months of fixes are waiting.** Changes since July that matter to this project. Each
one must be checked against the shipped `dist/` of the target version, not taken from
release notes (ADR 0012's rule):

| Change | Why it matters here | Source |
|---|---|---|
| Per-sender group tool policy resolved at trusted ingress (2026.7.2 line) | NVB-21: `toolsBySender` is silently inert on 7.1-2 and fails open | NVB-21 table |
| Native Signal mentions detected (`resolveSignalMentionFacts`, 2026.7.2 line) | NVB-30 | NVB-30 |
| **Podman** is a sandbox backend (`docker`, `podman`, `ssh`, `openshell`) | ADR 0012 found only `docker` and `ssh`, and NVB-25 had to build rootless Docker. Podman is rootless by design. Worth evaluating for NVB-14 | [sandboxing docs](https://docs.openclaw.ai/gateway/sandboxing/modes-scope-and-backend) |
| Signal: buffered messages could be skipped after a reconnect (fixed 2026.11.4) | May be related to NVB-31 (the gate missing inbound messages on signal-cli restart) | [2026.11.4](https://docs.openclaw.ai/releases/2026.11.4) |
| Signal approvals can be answered while the requesting turn waits (2026.11.12) | 👍/👎 approvals (ADR 0011) | [2026.11.12](https://newreleases.io/project/npm/openclaw/release/2026.11.12) |
| **`session.reset` default changed from `daily` to `none`** | Today every session resets at 04:00 because that was the default. After the upgrade nothing resets unless configured | [session docs](https://docs.openclaw.ai/concepts/session) |
| `agents.list` is now a legacy roster; keyed `agents.entries` is current | Our whole agent config. `openclaw doctor --fix` migrates it | [config migrations](https://docs.openclaw.ai/gateway/doctor/config-migrations) |
| Signal is a downloadable channel plugin (`@openclaw/signal`) | Core and plugin are installed and pinned separately | [Signal channel](https://docs.openclaw.ai/channels/signal) |

## 2. Target version

Whatever npm `latest` is on the day: `npm view openclaw dist-tags`. As of 2026-12-12 `latest` is
**2026.12.10**, the chosen target (Q6). Pin the exact version of core **and** `@openclaw/signal`, never a
range, never `@latest` at install time (ADR 0011 rule 1: upgrades are deliberate).

Read the shipped `dist/` of the chosen tag for the four things this project depends on.
Record the evidence in Q6:

1. `resolveRequesterToolPolicies` / sender resolved at trusted ingress (NVB-21 step 1)
2. Sandbox backends registered, and that `sandbox.mode: "all"` with our backend actually
   isolates. ADR 0012 learned that a missing backend looks entirely successful
3. MCP servers still spawned per gateway with `env` as configured, and `PYTHONPATH` still
   stripped (or not): `deploy/mcp-server.sh` depends on it
4. Whether any **per-agent** session reset exists. pi-cinema needs it (its Q3). The docs only
   show global, `resetByType` and `resetByChannel`

## 3. Known hazards (from August, still valid)

1. **SQLite migrates forward and can't be undone.** Snapshot `~/.openclaw/state/openclaw.sqlite`
   and every `~/.openclaw/agents/*/agent/openclaw-agent.sqlite` with the gateway stopped.
   Without them a rollback is impossible.
2. **Plugin-upgrade deadlock.** The installed Signal plugin's schema rejects the config the new
   plugin needs, and the new plugin won't install while config is invalid. Stash
   `channels.signal` out of `openclaw.json`, install, restore.
3. **Schema churn:** `agents.list` → `agents.entries`. Signal's flat `apiMode` / `autoStart` /
   `httpHost` / `httpPort` → `transport: {kind: "external-native", url}`.
4. **`Unrecognized key` can hide a removed control.** `openclaw config validate` reported the
   removal of `cliBackends` as an unrecognized key, which reads like a rename. Treat any
   unrecognized key under `tools`, `sandbox`, `agents`, `channels.signal` or `mcp` as a
   possible containment change until the replacement is found in `dist/`.
5. **"Applies without restarting" has lied before** (NVB-42). Restart the gateway after the
   upgrade, and verify the result from inside the unit, never from a login shell (NVB-101).
6. **Session keys may change.** Our routing and the gate's room checks key on canonical
   session keys (`agent:<id>:signal:group:<groupId>`). Check that `session.dmScope` and
   `session.scope` (`per-sender`) still exist under those names. Current docs mention
   `session.groupScope`.

## 4. Procedure

Do it in one sitting with the Pi reachable over SSH. The family group gets a heads-up: the
assistant is down for about an hour.

### 4.1 Prepare (no downtime)

- [ ] Choose the target tag. Read `dist/` for §2's four points and write the findings into Q6.
- [ ] Copy the live `openclaw.json` to the laptop. Run the target version's
      `openclaw doctor --fix` and `openclaw config validate` **against the copy** (e.g. with
      `npx openclaw@<tag>` and a scratch `OPENCLAW_STATE_DIR`). Diff the result against the live
      file. Every changed or removed key gets a line in the PR description.
- [ ] Add an explicit `session.reset` to the candidate config. Default suggestion: keep
      today's behaviour, `{ mode: "daily", atHour: 4 }`.
- [ ] Update `config/openclaw.example.json5` from the migrated copy, including its
      `VALIDATED against` header. This is the PR that ships with the upgrade.

### 4.2 Upgrade (downtime starts)

- [ ] Stop `wpa-openclaw.service` (and `wpa-gate`, so nothing queues against a half-upgraded gateway).
- [ ] Snapshot the SQLite files (§3.1) and `openclaw.json` to `~/.openclaw/pre-<tag>-backup/`.
- [ ] Stash `channels.signal`. Install core at the pinned tag, then `openclaw doctor --fix`. Doctor
      installs `@openclaw/signal` at the core's version itself. `plugins install` refuses while the
      config is invalid, so doctor goes first (Q6, 2026-12-12). Check `plugins list` shows signal 2026.12.10.
- [ ] Restore `channels.signal`, then `openclaw doctor --fix` again (migrates `transport`), then
      `openclaw config validate`. Investigate every unrecognized key (§3.4).
- [ ] **After** doctor: add `session.reset`, set `plugins.entries.skill-workshop.enabled: false`, remove
      it from `plugins.allow`, and set `plugins.entries.memory-core.config.dreaming.enabled: false`.
      Doctor deletes a Skill Workshop entry it has not stamped yet, so the order matters. Re-run doctor
      once and confirm `plugins list` still reads `disabled` and doctor reports "Dreaming: disabled".

### 4.3 Verify before the channel opens

Start the gateway **with the Signal channel disabled**, then run each check from inside the unit:

- [ ] Governance probe per agent (Q6/NVB-21): `openclaw agent --agent family -m "run: id -un"`
      must fail to find a shell. Same for `owner` and `builder` within their grants.
- [ ] Each agent's tool list matches its `alsoAllow`. Nothing extra, nothing silently gone
      (ADR 0010: not denying a tool is not the same as having it).
- [ ] `openclaw sandbox explain --agent <id>` for every agent: mode `all`, our backend, expected mounts.
- [ ] `READ_REFUSED`-style probe: one agent cannot read another's `agentDir` or workspace.
- [ ] `openclaw mcp probe` for `wpa` and `github` from inside the unit. Every agent sees only its own servers (ADR 0013).
- [ ] Provider timeout still `timeoutMs=900000` in the model-fetch log (NVB-104).
- [ ] The `main` auth store refill behaviour (ADR 0013, Q7) is unchanged or better. Note which.
- [ ] Unbound traffic still lands on `main`: `agents.defaults.systemAgent.agentId` is `main` and
      `agents.entries.main.workspace` is the Pi's path, not a laptop path.
- [ ] `wpa-mcp` runs on the host as uid 991 (`ps -o user,cmd` during a builder turn), and count the
      resident MCP children. 12.10 keeps one runtime per session.

### 4.4 Open the channel

- [ ] Enable `channels.signal`, start `wpa-gate`.
- [ ] Smoke test: owner DM, family group (with and without a mention), builder room, one
      👍/👎 approval, one `wpa__deploy` dry run, one outbox send through the gate.
- [ ] Watch the journal for an hour: no failover/cooldown storms, no `Unrecognized` warnings.

### 4.5 Rollback

If anything in 4.3 fails and can't be fixed in config within the window: stop the gateway,
reinstall `openclaw@2026.7.1-2` + `@openclaw/signal@2026.7.1`, restore the snapshot and the
old `openclaw.json`, re-run the 4.3 probes on the old version, and write down what failed.

## 5. After the upgrade (separate issues)

- **NVB-21** — add `toolsBySender` back, verified with two real senders.
- **NVB-30** — native mentions. Probably nothing to do beyond verifying.
- **Podman evaluation** — new issue if 4.3 goes cleanly. Compare with the rootless Docker
  from NVB-25 on: rootlessness, `sandbox explain` output, start latency, memory on the Pi
  (Waydroid is already resident). An ADR if it replaces Docker.
- **NVB-110** — the cinema agent, written against `agents.entries`.
- **NVB-111** — the internal `wpa` → `hearth` rename. After this upgrade, never during.

## 6. Done when

Everything in NVB-109's "Done when" list holds, the CHANGELOG has an entry under
`[Unreleased]` with what was found on hardware, and Q6 has a dated section for this upgrade.
