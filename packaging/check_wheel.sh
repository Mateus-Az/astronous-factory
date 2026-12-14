#!/usr/bin/env bash
# Builds the wheel and proves it in a clean virtual environment, away from the checkout.
# PYTHON=PROGRAM picks the interpreter (default python3), which needs setuptools for the offline build.
# WHEELHOUSE=DIR installs PyYAML from a folder of wheels instead of an index, for a machine without network.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# A copy, so that the build leaves no folder in the checkout.
mkdir "$work/tree"
cp -r "$repo/src" "$repo/pyproject.toml" "$repo/README.md" "$work/tree/"
"${PYTHON:-python3}" -m pip wheel "$work/tree" --no-deps --no-build-isolation --quiet -w "$work/dist"
"${PYTHON:-python3}" -m venv "$work/venv"
index=()
[[ -z ${WHEELHOUSE:-} ]] || index=(--no-index --find-links "$WHEELHOUSE")
"$work/venv/bin/python" -m pip install --quiet "${index[@]}" "$work"/dist/*.whl

cd "$work"
export ASTRONOUS_HOME="$work/home"
unset PYTHONPATH
run=("$work/venv/bin/python" -I -m astronous.interface.onboarding)

"$work/venv/bin/astronous" --help > /dev/null
"$work/venv/bin/python" -I -c "import astronous, sys; assert 'site-packages' in astronous.__file__, astronous.__file__"
"$work/venv/bin/python" -I -c "from astronous.interface.onboarding import load_catalog; names = {s.name for s in load_catalog().stacks}; assert len(names) == 9, names"

mkdir -p sample/db/migrate
printf 'test:\n\t@echo tests pass\n' > sample/Makefile
touch sample/db/migrate/001_first.sql
"${run[@]}" add sample --repository ssh://git.example/sample.git --yes > /dev/null
"${run[@]}" check sample --allow-run > /dev/null
test -f "$ASTRONOUS_HOME/astronous.yaml"
echo "check_wheel: ok ($(basename "$work"/dist/*.whl))"
