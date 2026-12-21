#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PHONELOCK_RELEASE_ENV:-$HOME/.config/phonelock-release/keystore.env}"

if [[ -z "${PHONELOCK_KEYSTORE_FILE:-}" && -f "$ENV_FILE" ]]; then
  # Local release builds keep the signing material outside the repository.
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

VERSION="${PHONELOCK_VERSION:-$(cd "$ROOT" && python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')}"

: "${PHONELOCK_KEYSTORE_FILE:?未配置 PHONELOCK_KEYSTORE_FILE；请先按 README 准备 release 签名}"
: "${PHONELOCK_KEYSTORE_PASSWORD:?未配置 PHONELOCK_KEYSTORE_PASSWORD}"
: "${PHONELOCK_KEY_ALIAS:?未配置 PHONELOCK_KEY_ALIAS}"
: "${PHONELOCK_KEY_PASSWORD:?未配置 PHONELOCK_KEY_PASSWORD}"

if [[ ! -f "$PHONELOCK_KEYSTORE_FILE" ]]; then
  echo "找不到 release keystore：$PHONELOCK_KEYSTORE_FILE" >&2
  exit 1
fi

export PHONELOCK_VERSION="$VERSION"
export PHONELOCK_VERSION_CODE="${PHONELOCK_VERSION_CODE:-1}"

cd "$ROOT/android"
./gradlew :app:assembleRelease --no-daemon --console=plain

APK="$ROOT/android/app/build/outputs/apk/release/app-release.apk"
if [[ ! -f "$APK" ]]; then
  echo "release APK 没有生成；请检查 Gradle 的签名配置。" >&2
  exit 1
fi

mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/phonelock-${VERSION}.apk"
cp "$APK" "$OUT"

SDK_ROOT="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}"
APKSIGNER="$(find "$SDK_ROOT/build-tools" -maxdepth 2 -name apksigner -type f 2>/dev/null | sort -V | tail -1 || true)"
if [[ -n "$APKSIGNER" ]]; then
  "$APKSIGNER" verify --print-certs "$OUT" >/dev/null
else
  echo "警告：找不到 apksigner，跳过签名校验。" >&2
fi

echo "$OUT"
