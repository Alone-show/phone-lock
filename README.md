# PhoneLock（快捷锁屏）

在同一个局域网内，用电脑的全局快捷键锁定安卓手机。

两端都装应用：电脑端是 Linux/KDE 托盘程序，手机端是安卓 App。两端自动发现后，在电脑和手机上各确认一次相同的 6 位码，就完成配对；以后在电脑上按全局快捷键（默认 `Ctrl+Alt+L`），或从托盘面板/菜单点锁定，手机会立即息屏并进入安全锁屏。快捷键可以在应用里直接修改。

不需要账号，不经过云端，运行时不需要数据线、开发者选项或 ADB（ADB 只用于把 APK 装进手机）。

## 功能边界

- 只支持锁定手机；不支持解锁、投屏、文件传输或远程控制其他功能。
- 电脑端面向本机的 KDE Wayland 桌面；电脑必须在已登录的 KDE 会话中，登录界面和已锁屏的电脑不响应快捷键。
- 手机为 Android 8.0 及以上，需要设置 PIN、图案或密码，并授予“设备管理员”锁屏权限。
- 手机端会显示已配对电脑是否在线；常驻通知只显示“已连接电脑”或“未连接电脑”。
- 手机开机后只恢复后台锁屏服务，不自动弹出 App 界面；部分厂商还需要手动允许自启动/后台高耗电。
- 局域网发现使用 UDP 组播和广播；路由器禁止组播或开启客户端隔离时，可以用手机屏幕上显示的 IP 手动配对。
- 不随电脑开机自启；登录 KDE 后由自启动项启动托盘应用。手机重启后服务会尝试恢复，部分系统不允许后台拉起时，打开一次 App 即可。

## 目录

```
phone-lock/
  install.sh                电脑端源码安装脚本（不需要 sudo）
  phonelock/                电脑端 Python 包（Qt 界面、发现、配对、锁屏）
  android/                  安卓端源码（Kotlin + Jetpack Compose）
  protocol/                 协议说明与 Python/Kotlin 共用的密码学测试向量
  tests/                    电脑端 pytest 测试
  packaging/                Debian 打包元数据
  scripts/                  deb、APK 和发布构建脚本
  .github/workflows/        标签触发的 Release 流程
  docs/                     紧凑托盘面板预览
```

## 电脑端安装

要求：Linux、KDE Plasma 6 Wayland。网络需要允许局域网内的 UDP 53319 和 TCP 53320。

### 方式一：deb 包

从 [GitHub Releases](https://github.com/Alone-show/phone-lock/releases) 下载 `phonelock_<版本>-1_all.deb`，然后安装：

```bash
sudo apt update
sudo apt install ./phonelock_1.0.1-1_all.deb
```

deb 使用系统的 Python 3、`python3-pyside6.*` 和 `python3-cryptography`，不捆绑第三方库；当前面向 Ubuntu 26.04 的软件源，其他版本需要能提供这些依赖。安装后命令是 `/usr/bin/phonelock`，并会安装应用图标、桌面入口和 KDE 登录自启动项。

### 方式二：源码安装（不需要 sudo）

需要 Python 3.11 或更高版本。

```bash
git clone https://github.com/Alone-show/phone-lock.git
cd phone-lock
./install.sh
```

`install.sh` 会：

- 在 `~/.local/share/phonelock/venv` 建独立 Python 环境，安装依赖；
- 生成启动器 `~/.local/bin/phonelock`；
- 写入应用入口和图标，供 KDE 识别应用身份；
- 写入登录自启动项，登录后以托盘方式启动。

如果终端提示找不到 `phonelock`，把 `~/.local/bin` 加入 `PATH`，或直接用 `~/.local/bin/phonelock`。

电脑端默认是**托盘应用**：已配对手机时，启动后只在系统托盘显示图标，不会弹出主窗口；首次使用或还没有配对手机时会自动打开设置窗口。需要主动打开设置窗口时运行 `phonelock --show`，或再次运行 `phonelock`（已运行的实例会显示设置窗口）。配对完成后，日常操作只需要点托盘图标弹出的小面板。

## 安卓端安装

从 [GitHub Releases](https://github.com/Alone-show/phone-lock/releases) 下载 `phonelock-<版本>.apk`（release 签名）。把它传到手机安装，或在已授权的电脑上执行（只替换目标序列号，不要误装到别的设备）：

```bash
adb -s <手机序列号> install -r phonelock-1.0.1.apk
```

如果手机上已经装过 debug 版，因为签名不同，需要先卸载旧版再安装 release 版；卸载会清除配对，需要重新配对一次。运行时不要求打开开发者选项或无线调试。

开发者也可以构建 debug 包：

```bash
cd android
./gradlew :app:assembleDebug
```

## 第一次使用

1. 电脑执行 `phonelock`。首次运行会自动打开设置窗口。
2. 手机打开“快捷锁屏”，按“首次设置检查”完成：
   - 通知权限；
   - 设备管理员（只授予“强制锁屏”，不授予擦除数据）；
   - 设置安全锁屏（PIN、图案或密码）；
   - 电池优化白名单（不同厂商入口名称略有不同，按界面按钮打开系统设置即可）；
   - 打开“允许局域网控制”服务，并保持通知栏有一个低优先级常驻通知。
3. 确认手机和电脑连在同一个 Wi-Fi。电脑“附近的手机”里出现手机后，选中它并点“配对选中的手机”。如果列表为空，点“手动输入 IP…”，填手机上显示的 `IP`（默认端口 53320）。
4. 两端屏幕都会显示同一个 6 位码。核对名称和码一致后，在两端各点一次“确认配对”。任一端取消或超过 60 秒，配对都不保存。
5. 配对成功后，“立即锁定手机”按钮可用。点它，手机会息屏并进入安全锁屏。之后关闭设置窗口即可，应用会继续留在托盘；以后左键点托盘图标就会弹出紧凑面板。

配对需要手机 App 在前台；手机在后台时不会弹出配对确认，电脑端会提示“对方当前不能配对，请把两台设备的 App 都切到前台后重试”。配对完成后，手机 App 可以退到后台。

## 设置电脑快捷键

默认快捷键是 `Ctrl+Alt+L`。可以随时修改：

- 右键托盘图标 → **修改快捷键…**；
- 或打开设置窗口 → “全局快捷键”一栏 → **修改快捷键…**。

在弹出的窗口里直接按下新的组合键后点“保存”。新快捷键会立即生效并写入配置，下次启动仍然有效。录制窗口直接读取系统键盘，所以能区分左、右 Shift：例如按住**右 Shift** 再按 `F12`，窗口会显示 `Right Shift+F12`，保存为 `RSHIFT+F12`。

组合键需要至少一个修饰键和一个主键。为了避免正常打字时误触，Shift 或右 Shift 只能搭配 `F1`–`F12` 这类非字母、非编辑键；Shift + 字母/数字、Shift + 方向键/空格/回车等会被拒绝。`Meta+L`（KDE 锁屏）、`Ctrl+Alt+Del` 和 `Ctrl+Alt+F1`–`F12` 等系统保留组合也会被拒绝。

如果当前用户无法直接读取键盘设备，录制窗口会退回普通按键序列输入，这种模式下无法区分左右 Shift，只能设置普通组合键。

录制新快捷键时，旧快捷键会暂停，避免按键时先触发锁屏。电脑端启动时会自动选择可用的快捷键方式：

### 方式 A：系统键盘监听（有 input 组权限时优先）

如果当前用户能读取 `/dev/input/event*`（通常因为属于 `input` 组），应用会直接监听键盘事件，匹配配置的快捷键。这种方式不依赖 KDE 的确认弹窗，Wayland 下也能用，并且修改快捷键后立即生效。应用只判断是否同时按下配置的修饰键和主键，**不记录、不保存、不上传其他按键**。

设置窗口会显示：

```
全局快捷键：Ctrl+Alt+L（系统键盘监听，无需 KDE 配置）。
```

这时直接按快捷键即可，不需要再做 KDE 绑定。想改用 KDE 自己的快捷键功能，可以把 `~/.config/phonelock/config.json` 里的 `"input_hotkey_enabled"` 改为 `false` 并重启应用，然后按方式 B/C 处理。

在另一台电脑上启用这个方式（需要重新登录才生效）：

```bash
sudo usermod -aG input "$USER"
```

不愿给应用读取键盘事件的权限也可以跳过这一步，应用会退回方式 B/C。

### 方式 B：KDE 自动注册成功

应用无法直接读键盘时，如果额外安装了可选的 `global-shortcut-portal` 依赖，会尝试通过 KDE 的全局快捷键接口注册配置的快捷键。这个依赖是 AGPL-3.0，不包含在 deb 和默认安装中；需要时可在源码安装环境里执行 `pip install global-shortcut-portal`。如果桌面弹出确认窗口并成功确认，设置窗口会显示“全局快捷键：…”，此时直接使用即可。

部分 KDE 版本不会弹出可用的确认窗口，会超时并显示失败；这时请用方式 C。

### 方式 C：手动绑定命令（KDE 方式不可用时）

1. 在应用里点“打开快捷键设置”，或手动打开 KDE“系统设置 → 键盘 → 快捷键”。
2. 点“添加 → 命令或脚本”。
3. 命令填：

   ```
   /usr/bin/phonelock lock
   ```

   用源码安装时改成 `~/.local/bin/phonelock` 的绝对路径；可以用 `command -v phonelock` 查看当前路径。

4. 绑定你想要的快捷键并保存。

应用没有成功启用系统键盘监听、也没有成功通过 KDE 注册时，会显示这组手动步骤和“打开快捷键设置”按钮。

手动命令不依赖主界面是否打开；它直接读取配对记录并向手机发起认证请求。可以用终端直接验证：

```bash
phonelock lock
phonelock status
```

不要同时启用“系统键盘监听”和同一个键的手动 KDE 命令；如果已经用方式 A，就不需要再配置方式 C。

## 使用

- 系统托盘：**左键**弹出紧凑面板，面板里可直接“立即锁定手机”、修改快捷键、“更多设置…”或退出；面板失去焦点或点 × 会收起。**右键**打开贴着托盘的菜单，包含“锁定当前手机”“切换目标手机”“修改快捷键…”“打开设置…”和“退出”。关闭设置窗口只隐藏到托盘，快捷键继续有效。
- 设置窗口的大按钮“立即锁定手机”：锁定当前目标手机。
- 手机端“锁屏服务”卡片会显示已配对电脑在线数量；已配对电脑列表显示“在线/离线”；常驻通知只显示“已连接电脑/未连接电脑”。电脑端应用需要保持运行且和手机在同一局域网。
- 多个手机时：在托盘菜单的“切换目标手机”里选择，或在设置窗口的“已配对手机”列表选中一台后点“设为当前目标”。快捷键始终只锁当前目标，不会因为另一台手机在线就改变对象。
- “解除配对”只删除这台电脑上的信任记录；如果手机上不再信任它，请在手机 App 的“已配对电脑”里也解除。

紧凑面板预览：

![紧凑托盘面板](docs/tray-panel-preview.png)

不需要窗口时，可在终端运行：

```bash
phonelock lock    # 锁当前目标；成功返回 0，没有目标/配置错误返回 2，手机离线返回 3，其它失败返回 4
phonelock status  # 列出已配对手机、当前目标与在线情况
```

说明：紧凑面板是一个无边框小窗口。KDE Wayland 不允许普通应用自行把窗口贴到托盘图标旁边，所以面板由系统放在当前活动屏幕上（常见是屏幕中央）；右键托盘菜单则由系统托盘直接弹出，位置贴着托盘图标。如果更习惯贴着托盘的菜单，用右键即可。

## 发布版本

仓库使用 GitHub Actions 的 `Release` 流程：推送 `v*` 标签后自动运行测试、构建 deb 和签名 release APK，并创建 GitHub Release。

发布前确认 `pyproject.toml` 的版本与标签一致（例如 `1.0.1` / `v1.0.1`），然后：

```bash
git tag v1.0.1
git push origin v1.0.1
```

Release 资产：

- `phonelock_<版本>-1_all.deb`
- `phonelock-<版本>.apk`
- `SHA256SUMS`

本地构建（需要 `dpkg-deb`、JDK 17、Android SDK 和 release 签名环境变量；签名密钥不提交到仓库）：

```bash
./scripts/build_release.sh
```

只构建 deb：

```bash
python3 scripts/build_deb.py
```

GitHub 仓库需要配置 Actions secrets：`ANDROID_KEYSTORE_BASE64`、`ANDROID_KEYSTORE_PASSWORD`、`ANDROID_KEY_ALIAS`、`ANDROID_KEY_PASSWORD`。本地构建时这些值可以由 `~/.config/phonelock-release/keystore.env` 提供（该文件不纳入版本控制）；`scripts/build_apk.sh` 会在缺少签名配置时停止。

## 配置、日志和隐私

电脑端文件：

- `~/.config/phonelock/config.json`：电脑 ID/名称、当前目标手机、通知设置；权限 `0600`。
- `~/.config/phonelock/trust.json`：已配对手机和配对密钥；权限 `0600`。**不要发给别人**。
- `~/.local/state/phonelock/desktop.log`：运行日志，不记录配对码或密钥。

手机端把配对密钥存在 App 私有存储，并关闭了云备份恢复。配对码只在内存中用于当前配对，不落盘。

电脑端的系统键盘监听（方式 A）只以只读、非阻塞方式打开 `/dev/input/event*`，在内存中匹配配置的快捷键组合；其他按键事件立即丢弃，不写日志、不做统计。可以设 `"input_hotkey_enabled": false` 关闭它。

局域网协议的安全说明：

- 设备发现公告只用于显示“附近设备”，不作为身份认证。
- 配对时两端各自生成临时 P-256 密钥，通过 ECDH 和 HKDF-SHA256 派生配对密钥，并显示相同的 6 位码供两端人工核对。
- 锁屏请求采用“手机发随机挑战 → 电脑用配对密钥做 HMAC → 手机验过才锁屏”的流程；结果也有 HMAC，电脑没收到有效结果时不会显示“已锁定”。
- 不防御已经控制这台电脑当前桌面会话的人；也不对发现公告或锁屏请求内容做加密。协议不传输密码、文件或通知。

完整字节级定义和测试向量见 [protocol/PROTOCOL.md](protocol/PROTOCOL.md) 与 `protocol/test-vectors.json`。

不要在不可信网络里给未知设备确认配对码，也不要把 53319/53320 端口映射到公网。收到没主动发起过的配对弹窗，请点取消/拒绝。

## 故障排查

| 现象 | 处理 |
| --- | --- |
| 电脑“附近的手机”为空 | 确认手机 App 在前台且“允许局域网控制”正在运行、两端同一 Wi-Fi；检查路由器是否拦截组播/客户端隔离；用手机界面上的 IP 手动配对。 |
| 配对提示“对方当前不能配对” | 把两端 App 都切到前台再试；手机在后台不会弹出配对确认。 |
| 配对超时或被拒绝 | 重新在电脑点配对，在 60 秒内完成两端确认。 |
| `phonelock lock` 提示手机不在线 | 手机 App 服务是否还开着；手机 Wi-Fi 是否断开或被厂商后台策略限制。可在手机“首次设置检查”里处理电池优化，并把 App 设为允许后台高耗电（vivo 等机型通常位于电池/后台管理设置中）。 |
| 锁屏提示“未启用设备管理员”或“没有安全锁屏” | 打开手机 App，按检查清单完成设备管理员和安全锁屏设置后重新配对/重试。 |
| 提示“配对校验失败/重新配对” | 两端信任记录不一致（例如只在一边解除了配对），在两边都解除后重新配对。 |
| 快捷键没反应 | 看应用“全局快捷键”一栏：若是系统键盘监听，确认用户仍在 `input` 组并且重新登录过；若是 KDE 方式失败，按“方式 C”手动绑定；确认命令里的路径存在。先用 `phonelock lock` 排除快捷键绑定问题。 |
| 找不到托盘图标/设置窗口 | 先运行 `phonelock --show` 打开设置窗口；KDE 也可能把图标收在系统托盘的展开箭头里。再次运行 `phonelock` 会唤起已运行的实例。 |
| 手机重启后无法锁屏 | 打开一次手机 App，确认服务重新运行；电脑端目标手机显示在线后再试。 |
| 电脑重启/重新登录后快捷键失效 | 登录 KDE 后应用应自动在托盘运行；如手动绑定了命令快捷键，它不依赖应用是否打开。 |
| deb 安装提示缺少 `python3-pyside6.*` | 执行 `sudo apt update` 后重试，并确认系统软件源包含 universe；也可以改用源码安装。 |
| release APK 无法覆盖安装 | 之前的 debug 版和 release 版签名不同，先卸载旧版再安装 release 版；卸载会清除配对，需要重新配对。 |
| 手机通知显示“未连接电脑” | 确认电脑端应用正在托盘运行、两端在同一 Wi-Fi，并且手机锁屏服务已开启；稍等几秒让局域网发现刷新。 |
| 手机重启后服务没有自动恢复 | 在 vivo/OPPO/小米等系统设置里允许“快捷锁屏”自启动和后台高耗电；系统仍拦截时，打开一次 App 即可恢复服务。 |

## 开发与测试

电脑端测试：

```bash
cd phone-lock
.venv/bin/pytest -q
```

安卓端单测和构建：

```bash
cd android
./gradlew testDebugUnitTest assembleDebug
```

跨端协议一致性由同一份 `protocol/test-vectors.json` 保证：Python 和 Kotlin 测试都验证 P-256 公钥、ECDH 共享秘密、转写哈希、配对密钥、6 位码、确认 MAC、锁屏 MAC 和四种结果状态 MAC。

协议/安全相关细节：

- 发现：UDP 53319，组播 `224.0.0.167`，同时发送本地广播。
- 控制：TCP 53320；消息是 4 字节大端长度（最大 64 KiB）加 UTF-8 JSON。
- 配对与锁屏的具体字段顺序、HKDF 标签和 HMAC 覆盖范围以 `protocol/PROTOCOL.md` 为准。

## 清理

deb 安装（先退出托盘应用）：

```bash
sudo apt remove phonelock
```

源码安装（先退出托盘应用）：

```bash
rm -f ~/.local/bin/phonelock \
      ~/.local/share/applications/io.github.phonelock.PhoneLock.desktop \
      ~/.config/autostart/io.github.phonelock.PhoneLock.desktop \
      ~/.local/share/icons/hicolor/scalable/apps/io.github.phonelock.PhoneLock.svg
rm -rf ~/.config/phonelock ~/.local/state/phonelock ~/.local/share/phonelock
```

手机端在系统设置里卸载“快捷锁屏”（卸载前可先在 App 内关闭服务；设备管理员会随卸载移除）。如果手动在 KDE 快捷键设置里添加过 `phonelock lock` 的命令快捷键，也请在快捷键设置里删除那条自定义快捷键。
