# PhoneLock（快捷锁屏）

PhoneLock 是一个局域网直连的双端应用：电脑端运行在 Windows 10/11 或 Linux/KDE，手机端运行在 Android。已配对电脑可以通过全局快捷键锁定手机，也可以在手机开启无障碍服务后让短视频切到下一个，或用老板键回桌面/返回上一个应用。默认不依赖账号、云服务或运行时 ADB；老板键也可以选择在手机内配对回环无线 ADB，用 shell 直接启动上一个 App。

## 特性

- 局域网自动发现，6 位配对码人工确认，无需账号或云端。
- 电脑托盘应用 + 可配置全局快捷键：锁屏（默认 `Ctrl+Alt+L`）、下滑短视频（默认 `Ctrl+Alt+N`）、老板键（默认 `Ctrl+Alt+B`）。
- 自定义命令：每条包含名称、全局快捷键和多行 sh 脚本；电脑经已认证连接下发给当前手机，由手机内已配对的回环 ADB 执行。成功以带签名的退出码 0 为准，超时或断线不会自动重试。
- 远程锁屏使用 Android 设备管理员；可选“兼容”改用无障碍锁屏动作，让远程锁屏后仍可用指纹解锁。
- 下滑快捷键通过无障碍手势实现，适合短视频的“下一个”操作。
- 老板键用一个热键切换：普通 App 里按一次回桌面，在桌面再按一次返回上一个可启动 App；不锁屏，无需重新解锁。
- 手机端显示已配对电脑在线状态；常驻通知只显示“已连接电脑”或“未连接电脑”。
- 电脑端不弹系统通知；锁屏/下滑/老板键结果在托盘面板显示，托盘菜单提供快捷操作。
- 电脑端面板检测并切换“登录时自动启动”，以系统实际启动项为准，关闭后重新登录不会自动运行。

## 技术栈

| 模块 | 技术选型 |
| --- | --- |
| 电脑端 | Python 3.11+、PySide6（Qt 6）、`cryptography`；Windows 使用 Win32 `RegisterHotKey` 与 IP Helper API；Linux 使用 evdev 原始输入监听、可选 KDE Global Shortcuts portal（AGPL-3.0，不随 deb 捆绑） |
| 手机端 | Kotlin、Jetpack Compose、Android 8.0+（minSdk 26 / targetSdk 36）、前台服务、设备管理员、无障碍服务 |
| 通信 | UDP 53319 发现、TCP 53320 控制；4 字节大端长度前缀 + UTF-8 JSON |
| 密码学 | P-256 ECDH、HKDF-SHA256、HMAC-SHA256；Python 与 Kotlin 共用 `protocol/test-vectors.json` |
| 电脑端打包 | Windows：PyInstaller + Inno Setup 安装器/便携包；Linux：Debian 包（使用系统 Python/PySide6/cryptography）或源码安装脚本（独立 venv） |
| 构建发布 | GitHub Actions（Linux/Windows 测试与发布）、pytest、Gradle、Android release 签名、deb 与 Windows 安装包构建 |

## 架构

### 总览

```text
┌──────────────────────────────────────┐          UDP 53319 发现          ┌──────────────────────────────────────┐
│ 电脑端（Windows 或 Linux/KDE，PySide6） │ ───────────────────────────────▶ │ 手机端（Android，Kotlin / Compose）   │
│                                      │                                  │                                      │
│ 托盘 / 面板 / 对话框                  │          TCP 53320 控制          │ 前台服务（specialUse）               │
│ 全局快捷键（Win32 / evdev / KDE portal）│ ◀──────────────────────────────▶ │ 发现 / 配对 / 锁屏 / 下滑与老板键     │
│ 发现、配对、锁屏、下滑与老板键控制器   │                                  │ 设备管理员 / 无障碍服务               │
│ 配置与信任记录                        │                                  │ 本地配对记录、在线状态、通知           │
└──────────────────────────────────────┘                                  └──────────────────────────────────────┘
```

### 电脑端

- **界面层**：PySide6 托盘应用。左键弹出托盘面板，右键打开托盘菜单；面板负责配对、目标手机切换、快捷键修改、自定义命令管理和登录自启动检测/切换。
- **业务层**：`PhoneLockController` 管理发现、配对、锁屏、下滑、老板键和自定义命令请求；网络请求在后台线程执行，不阻塞 Qt 主线程。
- **输入层**：Windows 使用 Win32 `RegisterHotKey` 在系统级注册锁屏、下滑、老板键及自定义命令快捷键（独立消息线程，不安装键盘钩子）；Linux 优先通过一个共享的 evdev 读取器匹配全部配置的快捷键，无法读取键盘时锁屏快捷键可回退到可选的 KDE Global Shortcuts portal（自定义命令仍只使用 Windows 或 evdev）。
- **存储层**：`config.json` 保存电脑 ID、当前目标手机、快捷键和自定义命令脚本；`trust.json` 保存已配对手机和配对密钥。Linux 放在 XDG 配置目录并使用 `0600`；Windows 放在 `%LOCALAPPDATA%\\PhoneLock` 并依赖每用户目录的 NTFS 权限。单实例在 Linux 使用本地套接字、在 Windows 使用命名管道。

### 手机端

- **界面层**：Jetpack Compose。显示服务状态、首次设置检查、附近电脑、已配对电脑及在线/离线状态。
- **网络层**：`NetworkRuntime` 管理 UDP 发现和 TCP 监听；配对、锁屏、下滑/老板键和自定义命令分别由独立协议处理器处理。
- **系统集成**：
  - `LockForegroundService`：`specialUse` 前台服务，维持局域网监听和常驻通知。
  - `DeviceAdminReceiver`：只申请 `force-lock`，用于 `DevicePolicyManager.lockNow()`。
  - `LockAccessibilityService`：可选，用于模拟电源键锁屏和下发上滑手势；不读取窗口内容。
  - `BootReceiver`：在开机、应用更新、用户解锁后尝试恢复后台服务。
- **存储层**：配对记录和密钥存在 App 私有 SharedPreferences，关闭云备份和设备迁移。

### 协议与安全

- **发现**：UDP 53319，组播 `224.0.0.167` 并发送本地广播；约每 2 秒广播一次，约 8 秒未收到即判离线。发现报文不用于身份认证。
- **控制**：TCP 53320，单连接只处理一次配对、锁屏、下滑或老板键请求。
- **配对**：双方生成临时 P-256 密钥，经 ECDH + HKDF-SHA256 派生配对密钥，显示相同的 6 位 SAS，由两端用户确认后保存。
- **锁屏**：手机生成随机挑战，电脑用配对密钥做 HMAC，手机验证后才调用锁屏；结果也带 HMAC。
- **下滑/老板键**：复用挑战-应答流程，但使用独立的 HMAC 标签；下滑通过无障碍 `dispatchGesture` 执行，老板键通过 `GLOBAL_ACTION_HOME` 回桌面，再通过最近任务卡片返回上一个应用。
- **可选 ADB 返回**：手机内使用无线调试配对回环 ADB；老板键返回时优先执行固定 `am start`。配对 UI 会自动与无线调试分屏，用数字键输入 6 位配对码；未配对、无线调试关闭或 shell 失败时回退到最近任务卡片。
- **自定义命令**：手机端默认关闭“允许电脑执行自定义脚本”，并必须已完成回环 ADB 配对。电脑经独立的 HMAC 挑战-应答流程下发脚本，手机验证后才用 shell 执行，只回传签名状态和退出码。脚本和输出都不写入日志；协议不返回输出。
- **边界**：只面向可信局域网；发现公告和请求内容不加密，不要映射到公网；应用不提供解锁、投屏、文件传输等能力。

完整字节级定义见 [protocol/PROTOCOL.md](protocol/PROTOCOL.md)，跨端测试向量见 [protocol/test-vectors.json](protocol/test-vectors.json)。

## 数据流

1. **发现**：电脑和手机周期性广播；双方根据 `device_id` 去重并维护在线状态。
2. **配对**：电脑或手机发起，双方计算 SAS；两端确认后才保存 `pair_key`。
3. **锁屏**：电脑发送 `lock_begin`，手机回 `lock_challenge`，电脑发 `lock_commit`，手机验证并锁屏后回 `lock_result`。
4. **下滑/老板键**：电脑发送 `gesture_begin`（`gesture=swipe_up` 或 `boss_toggle`），手机回 `gesture_challenge`，电脑发 `gesture_commit`，手机验证后执行动作并回 `gesture_result`。
5. **自定义命令**：电脑发送 `command_begin`（含 Base64 脚本），手机回 `command_challenge`，电脑发 `command_commit`；手机验证后检查脚本开关和回环 ADB，再执行并回 `command_result`。
6. **开机恢复**：`BootReceiver` 尝试重新启动前台服务；不会自动弹出 App 界面。部分厂商需额外允许自启动/后台高耗电。

## 快速开始

从 [GitHub Releases](https://github.com/Alone-show/phone-lock/releases) 下载对应版本的电脑端安装包和 `phonelock-<版本>.apk`（下面以 1.0.6 为例）。

### Windows

1. **普通用户请直接下载 `PhoneLock-Setup-<版本>-x64.exe` 运行安装器**（支持 Windows 10 22H2 / Windows 11 x64，普通用户即可，不需要管理员权限或单独安装 Python）。安装向导提供简体中文和 English，默认勾选“登录 Windows 时自动启动 PhoneLock”，桌面快捷方式可选，并附带“使用说明”。安装后也可以在托盘面板的“开机启动”中检测实际状态并开关，不必重新运行安装器。`PhoneLock-<版本>-windows-x64.zip` 仅作为免安装/便携版供高级用户使用，解压后运行 `PhoneLock.exe`。
2. 安装完成后会自动启动 PhoneLock。Windows 安全中心若询问网络访问，请只勾选“专用网络”并允许；否则自动发现可能不可用，但仍可手动输入手机 IP。开始菜单中提供 PhoneLock、“使用说明”和“卸载 PhoneLock”入口。
3. 首次启动显示配对面板；已配对后默认只显示托盘图标（Windows 11 默认折叠新图标，可在任务栏设置中固定）。左键托盘图标打开面板，右键打开菜单。
4. 手机端按下面的“手机端”步骤安装 APK 并开启服务。电脑和手机连接同一局域网，在“附近的手机”中选择手机配对；必要时用“手动 IP…”输入手机显示的地址。两端核对并确认相同的 6 位码。
5. 配对后使用面板按钮、托盘菜单或全局快捷键：默认锁屏 `Ctrl+Alt+L`、下滑 `Ctrl+Alt+N`、老板键 `Ctrl+Alt+B`。改键时在面板中点击“修改”，按下新的组合键后保存。

详细说明与故障排查见 [Windows 使用说明](docs/windows.md)。

### Linux / KDE

1. 下载 `phonelock_<版本>-1_all.deb`，安装：

   ```bash
   sudo apt install ./phonelock_1.0.6-1_all.deb
   ```

   也可以源码安装（Python 3.11+，不需要 sudo）：

   ```bash
   ./install.sh
   ```

2. 启动 `phonelock`，手机打开“快捷锁屏”，按 App 内检查清单完成通知、设备管理员、安全锁屏和后台权限设置，并开启锁屏服务。面板的“开机启动”可检测并切换登录后自动启动；关闭后需要手动运行 PhoneLock，快捷键才能使用。
3. 两端连接同一局域网（通常同一 Wi-Fi），在电脑“附近的手机”里选中手机配对；必要时手动输入手机显示的 IP。两端核对并确认相同的 6 位码。
4. 配对后可用托盘面板/托盘菜单或快捷键操作。默认快捷键：锁屏 `Ctrl+Alt+L`，下滑 `Ctrl+Alt+N`，老板键 `Ctrl+Alt+B`，可在面板修改。

### 手机端（Windows 与 Linux 通用）

已装 debug 版需先卸载，签名不同会清除配对：

```bash
adb -s <手机序列号> install -r phonelock-1.0.6.apk
```

手机端界面与协议在 Windows/Linux 电脑间完全一致。

## 使用与配置

- **锁屏**：默认使用设备管理员 `lockNow()`，下一次解锁需要 PIN/图案/密码。手机 App 的“兼容”开启无障碍服务后，远程锁屏改用 `GLOBAL_ACTION_LOCK_SCREEN`，允许指纹解锁；服务不可用时自动回退到设备管理员。
- **下滑**：需要手机开启“兼容”的无障碍服务，并停留在短视频界面。默认是手指上滑，切到下一个。Windows 上锁屏、下滑与老板键都通过系统全局快捷键注册；Linux 上下滑与老板键依赖 evdev 系统键盘监听。
- **老板键**：需要手机开启“兼容”的无障碍服务。手机在普通 App 里时按一次回到桌面，在桌面再按一次返回最近一个可启动 App；锁屏键仍单独保留。这个动作不锁屏，因此不会要求重新解锁。默认返回时打开最近任务并点击最上层卡片，具体动画和布局由手机厂商的桌面决定。
- **ADB 返回（可选）**：在手机 App 的“ADB 返回”卡片点“ADB 配对”，按弹窗提示打开无线调试并让系统配对弹窗保持打开；App 会和设置自动分屏，用数字键输入 6 位配对码。配对成功后老板键优先走手机内回环 ADB 的固定 `am start` 命令，不再依赖最近任务布局；配对失效时自动回退。此功能需要 Android 11+、开发者选项和无线调试，首次启用需要手动配对；它不会调用 `adb tcpip` 或重启 adbd。
- **自定义命令**：电脑面板的“自定义命令”卡片可以添加名称、全局快捷键和可多行的 sh 脚本；在手机上打开“允许电脑执行自定义脚本”并完成回环 ADB 配对后，按快捷键或点“执行”即可下发。脚本以 Android 的 shell 用户运行，不是 root，也不会获得 App 私有目录访问权；shebang、交互输入、stdout/stderr 回显不支持。脚本超时约 20 秒、同时最多执行 3 条，输出会被丢弃以防拖垮应用。成功只认带签名的退出码 0；超时或断线会提示“可能已执行”，不会自动重试。
- **Windows 快捷键限制**：使用 Win32 `RegisterHotKey`，不区分左右 Ctrl/Alt/Shift/Win，且注册的快捷键会被系统消费（前台应用收不到该按键）。`Win+L`、`Ctrl+Alt+Del` 等系统保留组合会被拒绝；快捷键被其他程序占用时可在面板中更换或重试。快捷键在已登录会话中有效，锁屏界面不响应。
- **安装与升级**：安装器按当前 Windows 用户安装，不显示安装范围选择也不触发 UAC；同版本或新版本安装器可直接覆盖升级并保留配置/配对数据。未配置代码签名证书时，SmartScreen 可能显示“Windows 已保护你的电脑”，点击“更多信息 → 仍要运行”即可继续；项目支持通过签名证书消除该提示（见 `docs/windows.md`）。
- **Windows 数据目录**：配置、配对密钥和日志保存在 `%LOCALAPPDATA%\PhoneLock`（不随漫游配置同步），默认继承该目录仅当前用户可访问的 NTFS 权限。卸载程序默认保留配对数据，卸载时会询问是否一并删除。
- **在线状态**：手机 App 显示已配对电脑在线数量；常驻通知只显示“已连接电脑/未连接电脑”。电脑端应用需要保持运行。
- **登录自启动**：Windows 使用当前用户注册表 `Run\PhoneLock`，Linux/KDE 使用 XDG 自启动项；面板显示系统实际状态，条目指向旧位置时提示修复。Windows 上在任务管理器禁用启动项后，面板会显示未开启，勾选即可恢复。卸载安装器会清理 Windows 启动项；Linux 源码安装没有卸载器，删除程序前请先在面板关闭开关。
- **命令行**：`phonelock lock`、`phonelock swipe`、`phonelock boss`、`phonelock status` 可用于测试或手动绑定；Windows 打包版对应 `phonelock-cli.exe lock/swipe/boss/status`。

## 项目结构

```text
phone-lock/
  install.sh                电脑端源码安装脚本（Linux）
  phonelock/                电脑端 Python 包（Qt 界面、发现、配对、锁屏、下滑、Win32 快捷键）
  android/                  安卓端源码（Kotlin + Jetpack Compose）
  protocol/                 协议说明与跨语言密码学测试向量
  tests/                    电脑端 pytest 测试
  packaging/                Debian 元数据与 Windows 打包配置（PyInstaller / Inno Setup）
  scripts/                  deb、APK、Windows 安装包和发布构建脚本
  docs/windows.md           Windows 使用、限制与故障排查
  .github/workflows/        标签触发的 Release 流程与 Windows CI
```

## 开发与测试

```bash
# 电脑端（Linux）
.venv/bin/pytest -q

# 电脑端（Windows PowerShell）
python -m pip install -e ".[dev,windows-build]"
python -m pytest -q

# 构建 Windows 安装包与便携包（需要 Inno Setup 6）
powershell -ExecutionPolicy Bypass -File .\scripts\build_windows.ps1

# 安卓端
cd android
./gradlew testDebugUnitTest assembleDebug
```

跨端协议一致性由 `protocol/test-vectors.json` 保证：Python 和 Kotlin 测试都验证配对、锁屏、下滑和老板键的密钥派生及 MAC。

## 发布

推送 `v*` 标签后，GitHub Actions 自动运行 Linux 与 Windows 测试，构建 deb、签名 release APK、Windows 安装器和便携包，并创建 Release。Release 资产包括：

- `phonelock_<版本>-1_all.deb`
- `phonelock-<版本>.apk`
- `PhoneLock-Setup-<版本>-x64.exe`
- `PhoneLock-<版本>-windows-x64.zip`
- `SHA256SUMS`

Android release 签名由仓库 Secrets 提供，密钥不提交到仓库。Windows 产物在未配置 `WINDOWS_SIGN_PFX_BASE64` / `WINDOWS_SIGN_PFX_PASSWORD` 时保持未签名，可能触发 Microsoft Defender SmartScreen 提示；配置对应 Secrets 后 CI 会用 `signtool` 签名并校验两个 exe 和安装器。每次推送到任意分支和 Pull Request 会运行 Windows CI 测试（见 `.github/workflows/windows-ci.yml`）。

## 范围与限制

- 除锁定手机、一次下滑手势、老板键和用户主动配置的 sh 脚本外，不支持解锁、投屏、文件传输或其他远程控制。
- 电脑端 Windows 版支持 Windows 10 22H2 / Windows 11 x64 的已登录会话；不支持 Windows ARM64（首版）、UAC 提示界面及已锁屏界面。Linux 版面向已登录的 KDE Wayland 会话。
- Windows 首次监听局域网端口时 Windows 安全中心可能弹出防火墙提示，请仅允许专用网络；若此前拒绝，可在“允许应用通过 Windows 防火墙”中放行，或在提示里改用“手动 IP…”。应用不会自动修改防火墙规则。
- 手机需要 Android 8.0 及以上，并设置安全锁屏。
- 发现使用 UDP 组播/广播；路由器禁止组播或开启客户端隔离时需手动输入 IP。
- 手机开机后只恢复后台服务，不自动打开 App；vivo/OPPO/小米等机型可能还需要允许自启动/后台高耗电。
- Windows 快捷键使用 `RegisterHotKey`，Win+L / Ctrl+Alt+Del 等系统组合被保留，左右 Shift 不区分，注册的快捷键会被系统消费；详见 [Windows 使用说明](docs/windows.md)。
- Linux 下滑与老板键快捷键依赖电脑端系统键盘监听；KDE portal 仅作为锁屏快捷键的可选回退。
