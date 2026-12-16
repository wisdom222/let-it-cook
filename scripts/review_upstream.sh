#!/bin/sh
# Manual comparison only. No working files, local branches or push URLs change.
set -eu
cd "$(dirname "$0")/.."
reviewed=9f629e494186bab87a19731037c3d03981a15d91
ref=refs/remotes/upstream/main
git fetch --no-tags --no-write-fetch-head https://github.com/walidboulanouar/freefall.git "refs/heads/main:$ref"
tip=$(git rev-parse "$ref")
printf 'Last reviewed %s\nUpstream main %s\n' "$reviewed" "$tip"
if [ "$tip" = "$reviewed" ]; then echo 'No upstream changes.'; exit 0; fi
git merge-base --is-ancestor "$reviewed" "$tip" || { echo 'Upstream history changed. Review both tips.' >&2; exit 1; }
git log --no-merges --format='%h %s' "$reviewed..$tip"
git diff --stat "$reviewed" "$tip" -- app src tests scripts protocol pyproject.toml LICENSE
