# PhoneLock（快捷锁屏）

PhoneLock 是一个局域网直连的双端应用：电脑端运行在 Linux/KDE，手机端运行在 Android。已配对电脑可以通过全局快捷键锁定手机，也可以在手机开启无障碍服务后让短视频切到下一个。两端不依赖账号、云服务或运行时 ADB。

## 特性

- 局域网自动发现，6 位配对码人工确认，无需账号或云端。
- 电脑托盘应用 + 可配置全局快捷键：锁屏（默认 `Ctrl+Alt+L`）、下滑短视频（默认 `Ctrl+Alt+N`）。
- 远程锁屏使用 Android 设备管理员；可选“兼容”改用无障碍锁屏动作，让远程锁屏后仍可用指纹解锁。
- 下滑快捷键通过无障碍手势实现，适合短视频的“下一个”操作。
- 手机端显示已配对电脑在线状态；常驻通知只显示“已连接电脑”或“未连接电脑”。
- 电脑端不弹系统通知；锁屏/下滑结果在托盘面板显示，托盘菜单提供快捷操作。

## 技术栈

| 模块 | 技术选型 |
| --- | --- |
| 电脑端 | Python 3.11+、PySide6（Qt 6）、`cryptography`、Linux evdev 原始输入监听、可选 KDE Global Shortcuts portal（AGPL-3.0，不随 deb 捆绑） |
| 手机端 | Kotlin、Jetpack Compose、Android 8.0+（minSdk 26 / targetSdk 36）、前台服务、设备管理员、无障碍服务 |
| 通信 | UDP 53319 发现、TCP 53320 控制；4 字节大端长度前缀 + UTF-8 JSON |
| 密码学 | P-256 ECDH、HKDF-SHA256、HMAC-SHA256；Python 与 Kotlin 共用 `protocol/test-vectors.json` |
| 电脑端打包 | Debian 包（使用系统 Python/PySide6/cryptography）或源码安装脚本（独立 venv） |
| 构建发布 | GitHub Actions、pytest、Gradle、Android release 签名、deb 构建 |

## 架构

### 总览

```text
┌──────────────────────────────────────┐          UDP 53319 发现          ┌──────────────────────────────────────┐
│ 电脑端（Linux / KDE，PySide6）        │ ───────────────────────────────▶ │ 手机端（Android，Kotlin / Compose）   │
│                                      │                                  │                                      │
│ 托盘 / 面板 / 对话框                  │          TCP 53320 控制          │ 前台服务（specialUse）               │
│ 全局快捷键（evdev / KDE portal）      │ ◀──────────────────────────────▶ │ 发现 / 配对 / 锁屏 / 下滑处理         │
│ 发现、配对、锁屏、下滑控制器           │                                  │ 设备管理员 / 无障碍服务               │
│ 配置与信任记录                        │                                  │ 本地配对记录、在线状态、通知           │
└──────────────────────────────────────┘                                  └──────────────────────────────────────┘
```

### 电脑端

- **界面层**：PySide6 托盘应用。左键弹出托盘面板，右键打开托盘菜单；面板负责配对、目标手机切换和快捷键修改。
- **业务层**：`PhoneLockController` 管理发现、配对、锁屏和下滑请求；网络请求在后台线程执行，不阻塞 Qt 主线程。
- **输入层**：优先通过 evdev 读取 `/dev/input/event*`，在内存中匹配配置的快捷键；无法读取键盘时，锁屏快捷键可回退到可选的 KDE Global Shortcuts portal。
- **存储层**：`config.json` 保存电脑 ID、当前目标手机和快捷键；`trust.json` 保存已配对手机和配对密钥，文件权限 `0600`。

### 手机端

- **界面层**：Jetpack Compose。显示服务状态、首次设置检查、附近电脑、已配对电脑及在线/离线状态。
- **网络层**：`NetworkRuntime` 管理 UDP 发现和 TCP 监听；配对、锁屏、下滑分别由独立协议处理器处理。
- **系统集成**：
  - `LockForegroundService`：`specialUse` 前台服务，维持局域网监听和常驻通知。
  - `DeviceAdminReceiver`：只申请 `force-lock`，用于 `DevicePolicyManager.lockNow()`。
  - `LockAccessibilityService`：可选，用于模拟电源键锁屏和下发上滑手势；不读取窗口内容。
  - `BootReceiver`：在开机、应用更新、用户解锁后尝试恢复后台服务。
- **存储层**：配对记录和密钥存在 App 私有 SharedPreferences，关闭云备份和设备迁移。

### 协议与安全

- **发现**：UDP 53319，组播 `224.0.0.167` 并发送本地广播；约每 2 秒广播一次，约 8 秒未收到即判离线。发现报文不用于身份认证。
- **控制**：TCP 53320，单连接只处理一次配对、锁屏或下滑请求。
- **配对**：双方生成临时 P-256 密钥，经 ECDH + HKDF-SHA256 派生配对密钥，显示相同的 6 位 SAS，由两端用户确认后保存。
- **锁屏**：手机生成随机挑战，电脑用配对密钥做 HMAC，手机验证后才调用锁屏；结果也带 HMAC。
- **下滑**：复用挑战-应答流程，但使用独立的 HMAC 标签；认证通过后通过无障碍 `dispatchGesture` 执行上滑。
- **边界**：只面向可信局域网；发现公告和请求内容不加密，不要映射到公网；应用不提供解锁、投屏、文件传输等能力。

完整字节级定义见 [protocol/PROTOCOL.md](protocol/PROTOCOL.md)，跨端测试向量见 [protocol/test-vectors.json](protocol/test-vectors.json)。

## 数据流

1. **发现**：电脑和手机周期性广播；双方根据 `device_id` 去重并维护在线状态。
2. **配对**：电脑或手机发起，双方计算 SAS；两端确认后才保存 `pair_key`。
3. **锁屏**：电脑发送 `lock_begin`，手机回 `lock_challenge`，电脑发 `lock_commit`，手机验证并锁屏后回 `lock_result`。
4. **下滑**：电脑发送 `gesture_begin`，手机回 `gesture_challenge`，电脑发 `gesture_commit`，手机验证后执行手势并回 `gesture_result`。
5. **开机恢复**：`BootReceiver` 尝试重新启动前台服务；不会自动弹出 App 界面。部分厂商需额外允许自启动/后台高耗电。

## 快速开始

1. 从 [GitHub Releases](https://github.com/Alone-show/phone-lock/releases) 下载对应版本的 `phonelock_<版本>-1_all.deb` 和 `phonelock-<版本>.apk`（下面以 1.0.4 为例）。
2. 电脑安装 deb：

   ```bash
   sudo apt install ./phonelock_1.0.4-1_all.deb
   ```

   也可以源码安装（Python 3.11+，不需要 sudo）：

   ```bash
   ./install.sh
   ```

3. 手机安装 release APK（已装 debug 版需先卸载，签名不同会清除配对）：

   ```bash
   adb -s <手机序列号> install -r phonelock-1.0.4.apk
   ```

4. 电脑启动 `phonelock`，手机打开“快捷锁屏”，按 App 内检查清单完成通知、设备管理员、安全锁屏和后台权限设置，并开启锁屏服务。
5. 两端连接同一局域网（通常同一 Wi-Fi），在电脑“附近的手机”里选中手机配对；必要时手动输入手机显示的 IP。两端核对并确认相同的 6 位码。
6. 配对后可用托盘面板/托盘菜单或快捷键操作。默认快捷键：锁屏 `Ctrl+Alt+L`，下滑 `Ctrl+Alt+N`，可在面板修改。

## 使用与配置

- **锁屏**：默认使用设备管理员 `lockNow()`，下一次解锁需要 PIN/图案/密码。手机 App 的“兼容”开启无障碍服务后，远程锁屏改用 `GLOBAL_ACTION_LOCK_SCREEN`，允许指纹解锁；服务不可用时自动回退到设备管理员。
- **下滑**：需要手机开启“兼容”的无障碍服务，并停留在短视频界面。默认是手指上滑，切到下一个视频；需要电脑端使用系统键盘监听。
- **在线状态**：手机 App 显示已配对电脑在线数量；常驻通知只显示“已连接电脑/未连接电脑”。电脑端应用需要保持运行。
- **命令行**：`phonelock lock`、`phonelock swipe`、`phonelock status` 可用于测试或手动绑定。

## 项目结构

```text
phone-lock/
  install.sh                电脑端源码安装脚本
  phonelock/                电脑端 Python 包（Qt 界面、发现、配对、锁屏、下滑）
  android/                  安卓端源码（Kotlin + Jetpack Compose）
  protocol/                 协议说明与跨语言密码学测试向量
  tests/                    电脑端 pytest 测试
  packaging/                Debian 打包元数据
  scripts/                  deb、APK 和发布构建脚本
  .github/workflows/        标签触发的 Release 流程
```

## 开发与测试

```bash
# 电脑端
.venv/bin/pytest -q

# 安卓端
cd android
./gradlew testDebugUnitTest assembleDebug
```

跨端协议一致性由 `protocol/test-vectors.json` 保证：Python 和 Kotlin 测试都验证配对、锁屏和下滑的密钥派生及 MAC。

## 发布

推送 `v*` 标签后，GitHub Actions 自动运行测试、构建 deb 和签名 release APK，并创建 Release。Release 资产包括：

- `phonelock_<版本>-1_all.deb`
- `phonelock-<版本>.apk`
- `SHA256SUMS`

Android release 签名由仓库 Secrets 提供，密钥不提交到仓库。

## 范围与限制

- 只支持锁定手机和一次下滑手势；不支持解锁、投屏、文件传输或远程控制其他功能。
- 电脑端面向已登录的 KDE Wayland 会话；登录界面和已锁屏的电脑不响应快捷键。
- 手机需要 Android 8.0 及以上，并设置安全锁屏。
- 发现使用 UDP 组播/广播；路由器禁止组播或开启客户端隔离时需手动输入 IP。
- 手机开机后只恢复后台服务，不自动打开 App；vivo/OPPO/小米等机型可能还需要允许自启动/后台高耗电。
- 下滑快捷键依赖电脑端系统键盘监听；KDE portal 仅作为锁屏快捷键的可选回退。
