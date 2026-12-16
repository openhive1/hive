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
set -euo pipefail

# A lookup that finds nothing makes git exit non-zero (128 with prompts off).
# `|| true` lets that reach the check below; under set -e alone it ended the
# script with git's code and no message.
TOKEN=$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill 2>/dev/null | sed -n 's/^password=//p') || true
if [ -z "$TOKEN" ]; then
    echo "hive-push: no stored GitHub credential found" >&2
    exit 9
fi

ASKPASS=$(mktemp)
trap 'rm -f "$ASKPASS"' EXIT
printf '#!/usr/bin/env bash\ncase "$1" in *Password*) echo "%s";; *) echo "x-access-token";; esac\n' "$TOKEN" > "$ASKPASS"
chmod +x "$ASKPASS"

GIT_TERMINAL_PROMPT=0 GIT_ASKPASS="$ASKPASS" git push "$@"
