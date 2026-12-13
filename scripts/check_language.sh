#!/usr/bin/env bash
# Refuses (exit 8) text that is not in English: accented Portuguese letters or common Portuguese words.
# The translations of the site are the only exception.
set -uo pipefail
# Under the C locale grep compares bytes, and every accented letter of English test data matched.
export LC_ALL=C.UTF-8
accented='[ãõçÃÕÇ]|[a-z](á|ê|í|ó|ú)[a-z]'
words='\b(não|para|que|uma|pelo|pela|quando|arquivo|tarefa|máquina|conta|teste|saida|estado|falha|fila|lote|sem|dono|erro)\b'
found=$(grep -rnIiE "$accented|$words" --exclude-dir={.git,__pycache__,node_modules,dist,fonts} --exclude={check_language.sh,package-lock.json} -- "${@:-.}" | grep -vE '^([^:]*/)?site/src/content/locales/[^:]+\.ts:')
[[ -z $found ]] && { echo "check_language: ok"; exit 0; }
cut -c1-180 <<< "$found" | head -40
echo "check_language: refused, $(wc -l <<< "$found") line(s)" >&2
exit 8
