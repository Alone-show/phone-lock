# 快捷锁屏 · Android 客户端

包名 `io.github.phonelock.android`，只使用本机局域网。协议以 `../protocol/PROTOCOL.md` 为准，
与电脑端共用 `../protocol/test-vectors.json`。

## 构建与单测

```bash
cd phone-lock/android
./gradlew :app:testDebugUnitTest :app:assembleDebug :app:lintDebug
```

- JDK 17，Gradle Wrapper 8.13，AGP 8.13.2，Kotlin 2.2.10，Compose BOM 2025.10.01
- `compileSdk = 36`，`minSdk = 26`，`targetSdk = 36`
- 本地 SDK 路径写在 `local.properties`（不纳入版本库）
- 测试资源直接指向 `../protocol`，没有另存一份 test-vectors 副本
- debug APK 输出：`app/build/outputs/apk/debug/app-debug.apk`

## Release 构建与签名

仓库根目录的 `scripts/build_apk.sh` 会读取 `PHONELOCK_KEYSTORE_FILE`、`PHONELOCK_KEYSTORE_PASSWORD`、`PHONELOCK_KEY_ALIAS`、`PHONELOCK_KEY_PASSWORD` 环境变量（本地也可放在 `~/.config/phonelock-release/keystore.env`），执行 `assembleRelease`，把签名 APK 复制到 `dist/phonelock-<版本>.apk`，并用 `apksigner` 校验签名。

`PHONELOCK_VERSION` 和 `PHONELOCK_VERSION_CODE` 可以覆盖 versionName/versionCode；默认分别是 `1.0.7` 和 `1`。没有签名配置时 release 构建不会生成可发布的签名 APK，构建脚本会直接报错。

GitHub Actions 的 `Release` 流程会在推送 `v*` 标签后使用仓库 secrets 完成同样的构建。

## 结构

- `core/`：帧编解码、字段校验、JDK 标准库密码原语（P-256 ECDH/HKDF/HMAC）、
  配对与锁屏协议、发现报文解析。
- `net/`：UDP 广播/组播发现、TCP 53320 监听、配对会话、锁屏事务处理。
- `data/`：已配对电脑和密钥的私有 SharedPreferences 存储。
- `controller/`：进程内状态、配对确认状态流、消息提示。
- `service/`：`specialUse` 前台服务、MulticastLock、开机恢复接收器。
- `admin/`：设备管理员接收器（只声明 `force-lock`）。
- `ui/`：Material3 Compose 中文界面（服务开关、本机 IP、设置检查、发现/配对/解除配对、
  6 位配对码确认弹窗）。

## 在线状态与通知

- 手机端“锁屏服务”卡片显示已配对电脑在线数量；已配对电脑列表显示“在线/离线”。
- 在线表示最近几秒内收到过已配对电脑的局域网发现广播；电脑端应用退出或不在同一网络时会变为离线。
- 常驻前台服务通知只显示连接状态：`已连接电脑` 或 `未连接电脑`，不显示其他等待提示。

## 开机恢复

`BootReceiver` 在 `BOOT_COMPLETED`、`MY_PACKAGE_REPLACED` 和 `USER_UNLOCKED` 时，如果用户之前开启过锁屏服务，会尝试恢复 `LockForegroundService`；不会自动弹出 App 界面。部分 vivo/OPPO/小米机型还需要在系统设置里手动允许“自启动/后台高耗电”，否则系统会拦截开机广播或后台启动；应用更新后如果后台拉起被限制，打开一次 App 即可恢复服务。

## 兼容

默认锁屏路径是 `DevicePolicyManager.lockNow()`，Android 会要求下一次使用强认证（PIN/图案/密码）解锁。可选的“兼容”在用户开启“快捷锁屏”无障碍服务后，优先调用 `AccessibilityService.performGlobalAction(GLOBAL_ACTION_LOCK_SCREEN)` 模拟按电源键；服务不可用时回退到 `lockNow()`。

无障碍服务配置声明 `canRetrieveWindowContent="false"`、`canPerformGestures="true"`，只接收窗口状态变化事件但不处理，不读取屏幕内容。Android 13+ 侧载应用可能需要在“应用信息”里允许“受限设置”后才能开启无障碍服务。

在 vivo 上点“无障碍设置”会直接打开“快捷锁屏”的无障碍详情页；其他系统回退到无障碍列表。无障碍开关和“允许”安全提示必须由用户手动确认，App 不能绕过。开启后 App 会在 10 秒内自动刷新绑定状态，也可点“重新检测”。

## 短视频下滑

`GestureRequestHandler` 处理电脑发起的 `gesture_begin` 请求，使用与锁屏相同但标签独立的 HMAC 挑战-应答。认证通过后调用 `LockAccessibilityService.swipeUp()`，通过 `dispatchGesture` 在屏幕中央从下往上滑一次；服务未连接返回 `accessibility_required`，系统未完成手势返回 `gesture_failed`，成功返回 `swiped`。下滑不会锁屏或解锁。

## 安全边界

- 发现报文不作为认证；配对码和 `pair_key` 不写日志。
- 配对在收到并验证对方 `pair_confirm` 且本地用户明确确认后才保存；拒绝、超时、取消、
  断线、校验失败都不会保存。重新配对同一电脑时替换旧密钥。
- 锁屏先验证 `lock_commit` 的 HMAC（常量时间比较），再检查设备管理员和安全锁屏，
  最后才调用 `lockNow()`。失败状态也带结果 HMAC；MAC 不通过时静默断开。
- 密钥只写入 App 私有存储；`allowBackup=false` 并排除全部备份/设备迁移域。
- 不申请设备擦除、解锁或其它远控能力。

## 真机验证记录

2026-12-21 在一台 vivo 手机（Android 17 / API 37，与电脑同一 /20 局域网）上验证：

- APK 安装、启动、Compose 中文界面与检查清单正常显示；
- 设备管理员授权、安全锁屏检测、通知权限、电池优化白名单、前台服务启动；
- UDP 53319 发现（电脑能发现手机，手机能发现电脑）与 TCP 53320 连通；
- 电脑发起的配对：两端显示相同的 6 位码，手机端确认后保存配对；
- 通过电脑端 CLI 与全局热键各触发一次真实锁屏，手机进入锁屏界面；手机已息屏时再次请求也返回成功。
- 手机端在线状态和通知：电脑端运行时显示“已连接电脑”，电脑端退出后显示“未连接电脑”；重新启动电脑端后恢复。
- 兼容：开启无障碍服务后，电脑发起锁屏，手机可用指纹解锁（vivo Android 17 实测）。
- 短视频下滑：电脑端 CLI 和全局快捷键触发，手机在短视频界面切到下一个视频（vivo Android 17 实测）。

验证中发现并修复了一个问题：Android 上无参 `MulticastSocket()` 已经绑定到临时端口，
再 `bind(53319)` 会失败，导致 UDP 发现没有监听；改为 `MulticastSocket(null)` 后正常。

尚未在真机验证：手机主动发起的配对界面、PC 图形界面的配对弹窗实际操作、真实重启后的开机广播恢复、
长时间息屏后厂商省电策略是否回收服务、配对过程中退到后台/旋转屏幕的交互。
