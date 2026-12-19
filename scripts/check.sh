#!/usr/bin/env bash
# Runs every check CI runs. Pass test name patterns to limit the tests.
set -euo pipefail
cd "$(dirname "$0")/.."
ruff check src tests
ruff format --check src tests
mypy
mypy --platform win32
git ls-files -co --exclude-standard '*.sh' | xargs -r -n1 bash -n
bash scripts/check_language.sh .
[[ -z ${ASTRONOUS_PRIVATE_TERMS:-} ]] || bash scripts/check_public.sh .
PYTHONPATH=src python3 -m unittest discover -s tests/unit -t . "${@/#/-k}"
