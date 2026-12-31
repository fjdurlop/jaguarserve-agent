#!/usr/bin/env bash
# Block commits that would publish private details.
#
#   check_never_publish.sh files <file>...   # pre-commit stage: staged files
#   check_never_publish.sh msg <msg-file>    # commit-msg stage: the commit message
#
# Always blocks AI session links and session trailers. Extra patterns (one
# extended regex per line, case-insensitive, '#' comments) are read from the
# gitignored file in NEVER_PUBLISH_FILE (default internal/never_publish.txt);
# when it is missing only the built-in patterns are checked.
set -euo pipefail

mode="${1:-}"
shift || true

patterns="$(mktemp)"
trap 'rm -f "$patterns"' EXIT

cat >"$patterns" <<'EOF'
claude\.ai/code/session
claude-session:
session_01[a-z0-9]{10,}
EOF

extra="${NEVER_PUBLISH_FILE:-internal/never_publish.txt}"
if [[ -f "$extra" ]]; then
  grep -vE '^[[:space:]]*(#|$)' "$extra" >>"$patterns" || true
else
  echo "check_never_publish: $extra not found, checking built-in patterns only" >&2
fi

status=0
case "$mode" in
  files)
    [[ $# -eq 0 ]] && exit 0
    if grep -nHIEi -f "$patterns" -- "$@"; then
      status=1
    fi
    ;;
  msg)
    msg_file="${1:?commit message file required}"
    # Skip git's comment lines (branch name, file list, etc.).
    if grep -vE '^#' "$msg_file" | grep -nIEi -f "$patterns"; then
      status=1
    fi
    ;;
  *)
    echo "usage: $0 files <file>... | msg <msg-file>" >&2
    exit 2
    ;;
esac

if [[ $status -ne 0 ]]; then
  echo >&2
  echo "check_never_publish: blocked. The lines above match a never-publish pattern" >&2
  echo "(session links, personal details, other projects, cloud account details)." >&2
  echo "Remove them and commit again." >&2
fi
exit $status
