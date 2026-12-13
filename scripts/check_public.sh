#!/usr/bin/env bash
# Refuses (exit 6) private data before it reaches a public repository.
# The private terms stay outside the repository: one regular expression per line in $ASTRONOUS_PRIVATE_TERMS.
set -uo pipefail
terms=${ASTRONOUS_PRIVATE_TERMS:-$HOME/.config/astronous/private-terms.txt}
[[ -s $terms ]] || { echo "check_public: set ASTRONOUS_PRIVATE_TERMS to a file with one pattern per line" >&2; exit 7; }
allowed='127\.0\.0\.1|0\.0\.0\.0|@example\.(com|org)|users\.noreply\.github\.com|uses: [a-z-]+/[a-z-]+@'
found=$(grep -rnIiEf "$terms" --exclude-dir={.git,.mypy_cache,__pycache__,node_modules,dist} --exclude=package-lock.json -- "${@:-.}" | grep -vE "$allowed")
[[ -z $found ]] && { echo "check_public: ok"; exit 0; }
cut -c1-180 <<< "$found" | head -40
echo "check_public: refused, $(wc -l <<< "$found") line(s)" >&2
exit 6
