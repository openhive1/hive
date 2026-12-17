#!/usr/bin/env bash
# Non-interactive push for hive automation (cron sessions, CI-adjacent tooling).
#
# Why this exists: plain `git push` here routes through Git Credential Manager,
# which pops an interactive OAuth browser window on some credentials. That is
# fine for humans, fatal for unattended nightly runs (CHARTER §4.2: agents must
# not need a human mid-run).
#
# This helper reads the GitHub token from the OS credential store at runtime
# and hands it to git via a throwaway askpass script. The token never appears
# in the remote URL, in git config, or in this repo.
#
# Exit codes: 0 pushed; 9 nothing to push with (no credential stored, a lookup
# that failed, or one that did not answer in time); 2 a bad
# HIVE_PUSH_LOOKUP_TIMEOUT; anything else is the exit code of git push.
set -euo pipefail

# The lookup must answer within this many seconds (HIVE_PUSH_LOOKUP_TIMEOUT
# overrides it). A helper that waits for a person would otherwise hold an
# unattended run forever, printing nothing: on 2026-12-18 the helper selector
# of a Git for Windows 2.56 never returned on the nightly box, stored token
# or not (#20).
LOOKUP_TIMEOUT="${HIVE_PUSH_LOOKUP_TIMEOUT:-20}"
case "$LOOKUP_TIMEOUT" in
    ''|*[!0-9]*)
        echo "hive-push: HIVE_PUSH_LOOKUP_TIMEOUT must be a whole number of seconds, not '$LOOKUP_TIMEOUT'" >&2
        exit 2
        ;;
esac

# Private (0700): holds the lookup's answer and, later, the askpass script.
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# A lookup that finds nothing makes git exit non-zero (128 with prompts off).
# That status is not read: an empty answer is what the check below reports.
printf 'protocol=https\nhost=github.com\n\n' > "$WORK/request"
git credential fill < "$WORK/request" > "$WORK/answer" 2>/dev/null &
LOOKUP=$!

# Stop the whole lookup, git's children first: the process that hangs is a
# child of git. A Windows process tree does not cover a cygwin child, and
# /proc does not cover a native one, so both are tried and neither is trusted.
stop_lookup() {
    local entry line pid
    if [ -r "/proc/$LOOKUP/winpid" ] && command -v taskkill >/dev/null 2>&1; then
        taskkill -F -T -PID "$(cat "/proc/$LOOKUP/winpid")" >/dev/null 2>&1 || true
    fi
    for entry in /proc/[0-9]*/stat; do
        [ -r "$entry" ] || continue
        read -r line < "$entry" || continue
        pid=${line%% *}
        set -- ${line##*) }  # after "(comm)": state, parent pid, ...
        [ "${2-}" = "$LOOKUP" ] && kill "$pid" 2>/dev/null || true
    done
    kill "$LOOKUP" 2>/dev/null || true
    wait "$LOOKUP" 2>/dev/null || true
}

waited=0
while kill -0 "$LOOKUP" 2>/dev/null && [ "$waited" -lt "$LOOKUP_TIMEOUT" ]; do
    sleep 1
    waited=$((waited + 1))
done
if kill -0 "$LOOKUP" 2>/dev/null; then
    stop_lookup
    echo "hive-push: the credential lookup did not answer within ${LOOKUP_TIMEOUT}s and was stopped; no push attempted" >&2
    exit 9
fi
wait "$LOOKUP" || true
TOKEN=$(sed -n 's/^password=//p' "$WORK/answer")
if [ -z "$TOKEN" ]; then
    echo "hive-push: no stored GitHub credential found" >&2
    exit 9
fi

ASKPASS="$WORK/askpass"
printf '#!/usr/bin/env bash\ncase "$1" in *Password*) echo "%s";; *) echo "x-access-token";; esac\n' "$TOKEN" > "$ASKPASS"
chmod +x "$ASKPASS"

GIT_TERMINAL_PROMPT=0 GIT_ASKPASS="$ASKPASS" git push "$@"
