#!/usr/bin/env bash
# Run from a checkout with the backend venv and the T115 history.
set -euo pipefail
cd "$(dirname "$0")/.."
python="$PWD/.venv/bin/python"
work=$(mktemp -d)
echo "Isolated build context: $work"
git archive HEAD . | tar -x -C "$work"
cp Dockerfile "$work/"
cp course-engine/prompt-check.mjs "$work/course-engine/"
PYTHONPATH=. "$python" course-engine/compare_requests.py baseline > "$work.baseline"
cd "$work"
for mode in clean marked; do
  echo "Checking $mode"
  (
    cd course-engine
    if [[ $mode == marked ]]; then
      node --input-type=module -e "import {mark} from './prompt-check.mjs'; mark(process.cwd())"
    fi
    npm ci --omit=dev --ignore-scripts --no-audit --no-fund --engine-strict
    pkg=node_modules/@openmaic/generation
    if [[ $mode == clean ]]; then
      cp -R "$pkg" "$work.package"
    fi
    diff -r "$work.package" "$pkg"
  )
  PYTHONPATH=. "$python" course-engine/compare_requests.py "$mode" < "$work.baseline"
  tag="edumind-prompt-check-$$-$mode"
  docker build --no-cache --progress=plain -t "$tag" .
  docker run --rm -i --network none --read-only -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=. \
    --entrypoint .venv/bin/python "$tag" course-engine/compare_requests.py "$mode" < "$work.baseline"
done
