#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VERSION="${PHONELOCK_VERSION:-$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')}"
export PHONELOCK_VERSION="$VERSION"

python3 scripts/build_deb.py --version "$VERSION"
bash scripts/build_apk.sh

DEB="$ROOT/dist/phonelock_${VERSION}-1_all.deb"
APK="$ROOT/dist/phonelock-${VERSION}.apk"
if [[ ! -f "$DEB" || ! -f "$APK" ]]; then
  echo "发布产物不完整。" >&2
  exit 1
fi

(
  cd "$ROOT/dist"
  sha256sum "$(basename "$DEB")" "$(basename "$APK")" > SHA256SUMS
)

echo "$DEB"
echo "$APK"
echo "$ROOT/dist/SHA256SUMS"
