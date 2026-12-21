#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PHONELOCK_PYTHON:-}"
if [[ -z "$PYTHON" ]]; then
  for candidate in python3.12 python3.13 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PYTHON="$candidate"
      break
    fi
  done
fi
if [[ -z "$PYTHON" ]]; then
  echo "找不到 Python 3.11 或更高版本。" >&2
  exit 1
fi

DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/phonelock"
VENV="$DATA_DIR/venv"
BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/phonelock"

mkdir -p "$BIN_DIR"
if [[ -e "$LAUNCHER" && ! -L "$LAUNCHER" ]]; then
  echo "$LAUNCHER 已存在且不是符号链接；为避免覆盖未知文件，安装已中止。" >&2
  echo "请先移走它，或手动把启动器指向 $VENV/bin/phonelock。" >&2
  exit 1
fi

echo "使用 $PYTHON 创建虚拟环境：$VENV"
"$PYTHON" -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip
echo "安装 PhoneLock 及其依赖…"
"$VENV/bin/pip" install --upgrade "$ROOT"

ln -sfn "$VENV/bin/phonelock" "$LAUNCHER"
"$VENV/bin/python" -m phonelock.install_assets --exec "$LAUNCHER"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
fi

echo
echo "安装完成。"
echo "1) 运行 phonelock 启动托盘应用（首次或未配对时会打开设置窗口）。"
echo "2) 手机安装 GitHub Releases 里的 release APK（或按 README 构建 debug APK），打开并按检查清单授权。"
echo "3) 两端在同一 Wi-Fi 时，在电脑端选择手机并确认相同的 6 位配对码。"
echo "若新开的终端找不到 phonelock，请把 $BIN_DIR 加入 PATH。"
echo "需要直接打开设置窗口时运行：phonelock --show"
echo "如果 PhoneLock 之前在运行，请先从托盘退出再重新运行 phonelock，以加载新代码。"
