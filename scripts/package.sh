#!/usr/bin/env bash
set -euo pipefail
version=$(cat VERSION)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
mkdir -p dist
archive="BMWF-v$version.zip"
git archive --format=zip --prefix="BMWF-v$version/" -o "dist/$archive" HEAD -- \
  app.py planner.py venues.py network_data.py region.py streets.py web FairMeetingPoint_Yandex.html LICENSE VERSION CHANGELOG.md START.md
unzip -tq "dist/$archive"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
unzip -q "dist/$archive" -d "$tmp"
(
  cd "$tmp/BMWF-v$version"
  python3 app.py --help >/dev/null
  test -s web/index.html && test -s web/style.css && test -s web/app.js
  test -s START.md
)
awk -v v="$version" '/^## / { if (found) exit; found = ($2 == v); next } found' CHANGELOG.md > dist/notes.md
test -s dist/notes.md
(cd dist && sha256sum "$archive" > SHA256SUMS && sha256sum -c SHA256SUMS)
