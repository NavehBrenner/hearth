# Spec — the `cinema` agent

**Issue:** [NVB-110](https://linear.app/naveh-brenner/issue/NVB-110) · **Status:** blocked on
NVB-109 and pi-cinema M4 · **Written:** 2026-12-12

The hearth-side half of [pi-cinema](https://github.com/NavehBrenner/pi-cinema). That repo
builds the tools: a player service (`cinemad`) that owns mpv, the Epson projector and the
Stremio addon client, plus a stateless stdio MCP server (`cinema-mcp`). This spec is only about
giving one OpenClaw agent those tools and nothing else. For the tools themselves, read
[pi-cinema `SPEC.md`](https://github.com/NavehBrenner/pi-cinema/blob/main/SPEC.md).

## 1. Shape

```
family ── Signal "Cinema" group ──▶ wpa-gate ──▶ OpenClaw
                                                   └─ agent cinema
                                                        tools = cinema__* only
                                                        │ stdio
                                                        ▼
                                                   cinema-mcp ──unix socket──▶ cinemad (pi-cinema)
                                                                               /run/pi-cinema/control.sock
```

The agent is a **narrow room agent** in the sense of ADR 0010: one bundle, one room, no
credentials. `cinemad` holds the only secrets (addon URLs and the projector password), outside
OpenClaw entirely.

## 2. What the agent can and can't do

Its entire tool surface is pi-cinema's: `search`, `episodes`, `streams`, `play`, `status`,
`pause`, `resume`, `seek`, `subtitles`, `audio_track`, `volume`, `stop`, `projector`.

It has **no** `exec`, `process`, file tools, `web_search`, `web_fetch`, memory writes or session
tools, and it can't message anyone but the room it was triggered from (ADR 0009 default send
list `["self"]`).

A successful injection can, at worst, play, pause, seek or power off the projector. No tool
takes a URL, a path or a shell string, and stream URLs never leave `cinemad`, so the agent
can't be talked into fetching or leaking anything. That's the capability-shaping test from
M4, applied to this agent.

## 3. Config (written against `agents.entries`, i.e. after NVB-109)

Sketch only. Validate against the installed version's `openclaw config schema` and follow the
existing per-line WHY comments in `config/openclaw.example.json5`.

```jsonc
"mcp": { "servers": {
  // No env, no secrets: cinema-mcp only talks to a local socket. Launcher sets its own
  // interpreter/path because OpenClaw strips PYTHONPATH (see deploy/mcp-server.sh).
  "cinema": { "command": "/usr/local/bin/cinema-mcp" }
}},
"agents": { "entries": {
  "cinema": {
    "workspace": "~/.openclaw/agents/cinema/workspace",   // own workspace, never shared
    "tools": {
      "profile": "minimal",
      "alsoAllow": [
        "cinema__search", "cinema__episodes", "cinema__streams", "cinema__play",
        "cinema__status", "cinema__pause", "cinema__resume", "cinema__seek",
        "cinema__subtitles", "cinema__audio_track", "cinema__volume", "cinema__stop",
        "cinema__projector",
        "cinema__speakers", "cinema__speaker_use",
        "cinema__speaker_pair", "cinema__speaker_forget"  // pair/forget: owner approval (NVB-114)
      ]
    },
    "sandbox": { "mode": "all" }
  }
}},
"channels": { "signal": { "groups": {
  "<cinema base64 groupId>": { "requireMention": false }   // allowlisted; family members on groupAllowFrom
}}},
"bindings": [
  { "agentId": "cinema", "match": { "channel": "signal", "peer": { "kind": "group", "id": "<cinema base64 groupId>" } } }
]
```

Model auth follows the existing pattern: its own xAI OAuth login per agent
(`openclaw models auth --agent cinema login --provider xai --method oauth`). A cheaper, faster
model is fine here, since every turn is a short tool call. Consider a per-agent model override.

The gate (`config.toml`) needs the Cinema group as a room with the family members as
principals, and send list `["self"]`.

## 4. Socket access

`cinema-mcp` runs as uid `openclaw` inside the gateway unit. pi-cinema creates
`/run/pi-cinema/control.sock` as `0660`, group `cinema`.

- [ ] `usermod -aG cinema openclaw`, then restart the gateway (group membership is read at process start)
- [ ] Check the unit's sandboxing (`ProtectSystem=full`, any `InaccessiblePaths`/`ReadWritePaths`) leaves `/run/pi-cinema` reachable
- [ ] Verify **from inside the unit** (NVB-101's lesson): `openclaw mcp probe cinema`, then one `cinema__status` call through an agent turn

## 5. Sessions and context clearing

The family wants context to clear after a while. Tool state doesn't depend on it: `cinemad`
keeps what's playing and the resume points, and the agent calls `status` when it needs them.

- After NVB-109 the global default is `session.reset: none`. NVB-109 sets it explicitly.
- Wanted for this room: idle reset after about 60 minutes, plus daily.
- If the upgraded version has no per-agent reset (NVB-109 §2.4 checks), the options are:
  `resetByType.group` (also hits the family group), a separate Signal account for cinema
  routed with `resetByChannel`, or a systemd timer that resets this agent's group session via
  the CLI. Decide and record it as an ADR. Tracked as pi-cinema #13.

## 6. Done when

Everything in NVB-110 holds, plus:

- [ ] Governance probe: asked to "run `id -un`" or "fetch https://example.com", the cinema agent has no tool to do either
- [ ] Tool list probe returns exactly the 13 `cinema__*` tools
- [ ] End to end from the Cinema group: play a public-domain film, seek ±30 s, Hebrew subtitles, stop, projector off
- [ ] CHANGELOG entry, and the example config carries the agent with WHY comments
