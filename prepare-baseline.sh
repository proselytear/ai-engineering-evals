#!/usr/bin/env bash
# Извлекаем контрольный исполнитель из проверяемой версии платформы.
set -euo pipefail
cd "$(dirname "$0")"
source_repo=../ai-engineering-harness
base=../harness-base
if [[ -e "$base" || -L "$base" ]]; then
  echo "Каталог $base уже занят. Для нового сравнения выберите отдельную папку." >&2
  exit 1
fi
tree=$(git -C "$source_repo" rev-parse --verify HEAD:examples/baseline)
mkdir "$base"
git -C "$source_repo" archive "$tree" | tar -xf - -C "$base"
git -C "$base" init -q
git -C "$base" add -- harness
git -C "$base" -c user.name=Course -c user.email=course@example.invalid commit -qm "Harness 1.0.0"
test "$(git -C "$base" rev-parse 'HEAD^{tree}')" = "$tree"
git -C "$base" rev-parse HEAD
