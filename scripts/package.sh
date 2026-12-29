#!/usr/bin/env bash
set -euo pipefail
version=$(cat VERSION)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
mkdir -p dist
archive="BMWF-v$version.zip"
git archive --format=zip --prefix="BMWF-v$version/" -o "dist/$archive" HEAD -- \
  FairMeetingPoint_Yandex.html LICENSE VERSION CHANGELOG.md
unzip -tq "dist/$archive"
awk -v v="$version" '/^## / { if (found) exit; found = ($2 == v); next } found' CHANGELOG.md > dist/notes.md
test -s dist/notes.md
(cd dist && sha256sum "$archive" > SHA256SUMS && sha256sum -c SHA256SUMS)
