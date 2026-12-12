#!/usr/bin/env bash
# The alarm test for check-agent-auth.sh, on a fixture rather than the live box.
#
# ponytail: a shell script beside the thing it tests, not a pytest — it needs the
# sqlite3 CLI, which exists on the Pi and not in CI, and a test that only ever
# skips is theatre. Run it on the Pi after changing the checker:
#
#   bash deploy/check-agent-auth.test.sh
#
# Asserts both directions: a green tree exits 0, and an agent missing one of the
# default agent's profile ids exits 1 and is named.

set -u

script=${1:-$(dirname "$0")/check-agent-auth.sh}
command -v sqlite3 >/dev/null || { echo "SKIP: no sqlite3 (run this on the Pi)"; exit 0; }

fx=$(mktemp -d)
trap 'rm -rf "$fx"' EXIT
mkdir -p "$fx/agents/main/agent" "$fx/agents/bob/agent"
# The 2026.12.10 roster shape. Case 7 covers the pre-upgrade `agents.list` one.
printf '%s' '{"agents":{"defaults":{"systemAgent":{"agentId":"main"}},"entries":{"main":{},"bob":{}}}}' >"$fx/openclaw.json"

seed() {
	sqlite3 "$fx/agents/$1/agent/openclaw-agent.sqlite" \
		"CREATE TABLE auth_profile_store(store_key TEXT, store_json TEXT, updated_at INT);
		 INSERT INTO auth_profile_store VALUES('primary','{\"profiles\":{$2}}',1);"
}

run() { OPENCLAW_CONFIG="$fx/openclaw.json" OPENCLAW_AGENTS_DIR="$fx/agents" bash "$script"; }

rc=0

# 1. bob holds everything main does — nothing inherits.
seed main '"xai:a@b.com":{}'
seed bob '"xai:a@b.com":{}'
if run >/dev/null 2>&1; then
	echo "ok   matching profile ids exit 0"
else
	echo "FAIL matching profile ids should exit 0"; rc=1
fi

# 2. main gains a profile bob lacks — bob inherits it. This is the NVB-17 shape:
#    one agent's calendar token mirrored into main and read through by everyone.
rm -f "$fx/agents"/*/agent/openclaw-agent.sqlite
seed main '"xai:a@b.com":{},"google:cal":{}'
seed bob '"xai:a@b.com":{}'
out=$(run 2>&1) && { echo "FAIL an inherited profile should exit 1"; rc=1; } || {
	case "$out" in
		*"VIOLATION"*"google:cal"*) echo "ok   inherited profile named and exits 1" ;;
		*) echo "FAIL violation did not name google:cal"; rc=1 ;;
	esac
}

# 3. A tool credential held by EVERY agent inherits nothing — but it still must not
#    be in the auth store at all (ADR 0013). Rule 2 alone would pass this.
rm -f "$fx/agents"/*/agent/openclaw-agent.sqlite
seed main '"xai:a@b.com":{},"google:cal":{}'
seed bob '"xai:a@b.com":{},"google:cal":{}'
out=$(run 2>&1) && { echo "FAIL a tool credential in the store should exit 1"; rc=1; } || {
	case "$out" in
		*"TOOL credential"*"google:cal"*) echo "ok   tool credential caught even when nothing inherits" ;;
		*) echo "FAIL did not report google:cal as a tool credential"; rc=1 ;;
	esac
}

# 4. A store that exists but cannot be read must not read as "holds nothing".
#    A corrupt file, because the cause does not matter — permissions, corruption or
#    a bad disk all produce the same silent pass if the error is swallowed.
rm -f "$fx/agents"/*/agent/openclaw-agent.sqlite
seed main '"xai:a@b.com":{}'
printf 'not a database' >"$fx/agents/bob/agent/openclaw-agent.sqlite"
out=$(run 2>&1); rc_run=$?
if [ "$rc_run" = 2 ] && case "$out" in *"Could not read"*bob*) true ;; *) false ;; esac; then
	echo "ok   unreadable store exits 2 rather than passing silently"
else
	echo "FAIL unreadable store should exit 2 and name bob (got $rc_run)"; rc=1
fi

# 4b. …and the VERDICT TABLE must say so too. It used to print VIOLATION for an agent
#     it could not read — main's ids all look un-held when there are no ids to compare
#     — which paged the owner hourly about a credential leak that was a read failure
#     (NVB-49). The prose below the table was right; the table was not.
case "$(printf '%s\n' "$out" | grep '^bob')" in
	*VIOLATION*) echo "FAIL table printed VIOLATION for a store it could not read"; rc=1 ;;
	*unreadable*) echo "ok   unreadable store reads 'unreadable' in the table, not VIOLATION" ;;
	*) echo "FAIL table did not mark bob unreadable"; rc=1 ;;
esac

# 5. The NVB-49 shape end to end: an idle agent under the unit's own protections. Its
#    database is in WAL mode with no -shm sidecar, because the sidecar exists only
#    while some connection holds the database open and nothing is talking to it — and
#    a read-only open still has to CREATE that sidecar.
#
#    It takes a read-only MOUNT to reproduce, which is why the first investigation
#    missed it: an unwritable directory is not enough, SQLite opens a checkpointed WAL
#    database fine through EACCES and only fails on EROFS. Hence `systemd-run`, the
#    same ProtectSystem=strict the unit runs under, and hence sudo.
rm -f "$fx/agents"/*/agent/openclaw-agent.sqlite
seed main '"xai:a@b.com":{}'
seed bob '"xai:a@b.com":{}'
sqlite3 "$fx/agents/bob/agent/openclaw-agent.sqlite" "pragma journal_mode=wal;" >/dev/null
rm -f "$fx/agents/bob/agent/"*-shm "$fx/agents/bob/agent/"*-wal
if sudo -n true 2>/dev/null; then
	sudo systemd-run --quiet --pipe --property=ProtectSystem=strict \
		--setenv=OPENCLAW_CONFIG="$fx/openclaw.json" --setenv=OPENCLAW_AGENTS_DIR="$fx/agents" \
		bash "$(cd "$(dirname "$script")" && pwd)/$(basename "$script")" >/dev/null 2>&1 \
		&& echo "ok   an idle agent's WAL store is read under a read-only mount" \
		|| { echo "FAIL idle WAL store under ProtectSystem=strict should still be read"; rc=1; }
else
	echo "SKIP read-only-mount case needs sudo (chmod does not reproduce it)"
fi

# 6. Model providers other than the default one are not strays.
rm -f "$fx/agents"/*/agent/openclaw-agent.sqlite
seed main '"anthropic:a@b.com":{}'
seed bob '"anthropic:a@b.com":{}'
if run >/dev/null 2>&1; then
	echo "ok   a second model provider is not a stray"
else
	echo "FAIL anthropic: should be an allowed model prefix"; rc=1
fi

# 7. The pre-2026.12.10 `agents.list` shape still parses (a rollback lands here).
printf '%s' '{"agents":{"list":[{"id":"main","default":true},{"id":"bob"}]}}' >"$fx/openclaw.json"
if run >/dev/null 2>&1; then
	echo "ok   legacy agents.list roster still read"
else
	echo "FAIL legacy agents.list roster should still be read"; rc=1
fi

# 8. A roster the checker cannot parse must not pass. Reading only `agents.list`
#    after the upgrade found zero agents and printed OK (NVB-109).
printf '%s' '{"agents":{"entriez":{}}}' >"$fx/openclaw.json"
out=$(run 2>&1); rc_run=$?
if [ "$rc_run" = 2 ]; then
	echo "ok   empty roster exits 2 rather than passing"
else
	echo "FAIL empty roster should exit 2 (got $rc_run)"; rc=1
fi

exit "$rc"
