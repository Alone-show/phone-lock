# PhoneLock Windows 使用说明

## 支持范围

- Windows 10 22H2、Windows 11，x64；普通用户即可运行，无需管理员权限。
- PhoneLock 只控制同一局域网中已配对的 Android 手机：远程锁屏与一次上滑手势（短视频“下一个”）。不支持解锁、投屏、文件传输、Windows ARM64 首版或 UAC/锁屏界面操作。
- Android 手机端、通信协议与手机端界面和 Linux 版完全一致，无需为 Windows 单独安装手机端。

## 安装

1. **推荐普通用户**从 GitHub Releases 下载 `PhoneLock-Setup-<版本>-x64.exe` 并运行安装器。安装向导提供简体中文和 English；`PhoneLock-<版本>-windows-x64.zip` 是免安装便携版，适合高级用户临时使用，不需要运行安装器。
2. 安装器默认安装到当前用户的 `%LOCALAPPDATA%\Programs\PhoneLock`，不会弹出“为所有用户安装”的范围选择，也不需要管理员权限。新版本安装器可以直接覆盖升级，配置与配对记录会保留。
3. 安装选项：
   - **默认勾选“登录 Windows 时自动启动 PhoneLock”**（推荐，取消后每次需手动启动才能使用快捷键）。它写入当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，启动参数为 `--tray`，即静默进入托盘。安装后可在托盘面板的“开机启动”中检测实际状态并随时开关，不必重新运行安装器；卸载时会自动清理启动项；
   - “创建桌面快捷方式”默认不勾选，可自行勾选；开始菜单始终创建 PhoneLock、“使用说明”和“卸载 PhoneLock”入口；
   - 安装完成后默认勾选“立即启动 PhoneLock”。
4. 程序目录随附中文 `README-Windows.txt`，也可从开始菜单“使用说明”打开，涵盖防火墙、Windows 11 托盘固定、配对、快捷键与卸载说明。
3. 首次启动时，Windows 安全中心可能弹出“是否允许 PhoneLock 在网络上通信”。请只勾选**专用网络**并允许。应用需要：
   - 入站 UDP 53319：局域网自动发现；
   - 入站 TCP 53320：手机主动发起配对时使用；
   - 访问同一局域网中手机的 TCP 53320 为出站连接，通常无需额外规则。
4. 应用**不会自动修改 Windows 防火墙**。如果误点了“不允许”或自动发现不到手机，可以：
   - 在“Windows 安全中心 → 防火墙和网络保护 → 允许应用通过防火墙”中找到 PhoneLock（或 `PhoneLock.exe` 路径）并允许专用网络；或
   - 不启用自动发现，在面板中点击“手动 IP…”，填写手机 App 显示的 IPv4 地址（可带端口，默认 `53320`）。手动配对、锁屏和下滑均为出站 TCP 连接。

## 快速上手

1. 手机按 README 安装 APK，完成通知、设备管理员、安全锁屏与后台权限检查，开启锁屏服务。
2. 电脑和手机连接同一 Wi-Fi/局域网。电脑启动 `PhoneLock.exe`，首次启动会自动显示面板；配对完成后默认只在系统托盘显示图标。
3. 在“附近的手机”里选择手机点“配对”，或使用“手动 IP…”。两端核对并确认相同的 6 位配对码。
4. 通过面板按钮、托盘菜单或全局快捷键使用：
   - 锁屏默认 `Ctrl+Alt+L`；
   - 下滑短视频默认 `Ctrl+Alt+N`；
   - 老板键默认 `Ctrl+Alt+B`（普通 App 按一次回桌面，在桌面再按一次返回上一个应用）。
5. 电脑端保持运行；手机端后台服务需保持开启，部分厂商需额外允许自启动/后台高耗电。

## 托盘与界面

- **左键**单击托盘图标打开面板；**右键**打开托盘菜单（锁屏、下滑、老板键、切换目标手机、打开面板、退出）。
- Windows 11 默认把新应用的托盘图标折叠到“^”隐藏图标区。可在任务栏设置中打开“其他系统托盘图标”里对应的 PhoneLock 开关，或把图标拖到任务栏常驻区。
- 面板靠近鼠标/托盘所在显示器的右下角显示，失焦时自动收起；“×”只收起面板。真正退出应用请使用托盘菜单的“退出”。
- 面板支持拖动标题区；高 DPI 缩放下会按当前屏幕可用区域调整位置。
- 重复启动 `PhoneLock.exe` 不会产生第二个实例，而是唤起已运行实例的面板；单实例通过当前用户的命名管道实现。

## 快捷键

- Windows 使用系统 `RegisterHotKey` 注册锁屏、下滑、老板键和自定义命令的全局快捷键，在任意焦点窗口下都可用（仅限当前已登录用户会话）。
- 修改：点击面板中对应快捷键旁的“修改”，在输入框中按下新组合，再点“保存”。不同动作不能使用相同的主键（例如已用 `Ctrl+Alt+W` 时不能再用 `Ctrl+Shift+W`）。
- 自定义命令：在面板的“自定义命令”中填写名称、录制快捷键并输入多行 sh 脚本，再点“保存”。命令通过已认证连接发送给当前手机，由手机内已配对的回环 ADB 执行；需要先在手机 App 的 ADB 区域打开“允许电脑执行自定义脚本”。只有手机返回带签名的退出码 0 才算成功，超时或断线不会自动重试。
- 校验规则：
  - 至少包含 Ctrl、Alt、Shift 或 Win 之一；
  - 单独用 Shift 搭配字母、数字或编辑键不安全，会被拒绝；
  - `Win+L`、`Ctrl+Alt+Del` 等 Windows 系统保留组合会被拒绝；
  - 如果组合已被其他程序注册，面板会显示“快捷键被占用”。可更换组合，关闭占用该组合的程序后点“重试”。
- Windows 上左右 Ctrl/Alt/Shift/Win 不做区分，配置中的 `LSHIFT`/`RSHIFT` 都按通用 `Shift` 处理。
- `RegisterHotKey` 触发时会消费该组合键，当前前台应用不会收到这次按键；这是默认快捷键行为的预期结果。
- 部分键盘布局中 `Ctrl+Alt` 与 AltGr 组合重叠，如果按键异常可改用 `Ctrl+Shift+…` 或 `Win+Shift+…` 等组合，以实际能否注册成功为准。
- 快捷键在锁屏界面不响应（Windows 会阻止应用注册的全局热键在安全桌面工作）。

## 数据与权限

- 配置、配对密钥和日志位于 `%LOCALAPPDATA%\PhoneLock`：
  - `config.json`：电脑 ID、当前目标手机、快捷键和自定义命令脚本（明文保存，权限沿用当前用户配置目录）；
  - `trust.json`：已配对手机与配对密钥；
  - `logs\desktop.log`：轮转日志（最多约 1 MB × 4）。
- 不使用 `%APPDATA%` 漫游目录，避免配对密钥随域漫游同步。该目录继承当前用户 `LocalAppData` 的 NTFS 权限（仅当前用户、SYSTEM、管理员可访问），应用不会额外修改 ACL。
- Windows 上 POSIX 的 `0600/0700` 没有直接对应项；安全边界由每用户目录权限保证。验证方式：用另一标准 Windows 用户登录，尝试读取当前用户的 `trust.json` 应被拒绝。
- 不存在从 Linux 迁移配置的需求；两个系统的数据目录相互独立。JSON 格式和字段保持不变。

## 网络与发现

- 发现使用 UDP 53319 组播 `224.0.0.167`（同时发送广播）；应用通过 Windows IP Helper API 枚举已启用、非回环的 IPv4 网卡，对每个网卡加入组播并发送定向广播与全网广播。每 15 秒检查一次网卡变化，切换 Wi-Fi 或 VPN 后会自动更新发送目标。
- 配对/锁屏/下滑的控制连接使用 TCP 53320，单次握手，挑战-应答与 HMAC 校验逻辑和 Linux/Android 完全相同。
- 如果路由器禁止组播、开启客户端隔离，或电脑有多块网卡/VPN 导致自动发现不稳定，请使用面板的“手动 IP…”填写手机地址。
- TCP 配对监听在 Windows 上使用独占绑定，不会被其他进程抢占端口。若端口已被其他程序占用，面板会提示“电脑端配对监听端口不可用”。

## 自动启动

- 面板的“开机启动”显示当前用户的实际自启动状态。勾选会写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 的 `PhoneLock` 值，命令为 `"<当前程序路径>" --tray`；取消勾选会删除该值和对应的启动批准标记，不修改其他程序的启动项，也不需要管理员权限。
- 每次打开面板都会重新检测。若安装目录发生变化、注册表值仍指向旧的 `PhoneLock.exe`，面板会提示“指向其他位置”；重新勾选会改用当前程序路径。
- 如果曾在任务管理器的“启动”页禁用 PhoneLock，注册表 Run 值可能仍然存在，但系统不会启动它。面板会把它识别为未开启；重新勾选会清除该禁用标记并恢复启动。
- 安装器中的“登录时自启动”和面板开关使用同一个 Run 值。安装时可取消勾选，之后用面板开启；便携版也可通过面板写入当前解压位置的启动项。
- 自启动时 `--tray` 表示静默启动：即使尚未配对也不会弹面板，只显示托盘图标；手动双击启动时，若尚未配对会自动显示面板便于配对。
- 也可在 `shell:startup` 文件夹放入快捷方式，目标加 `--tray` 参数；这类手工快捷方式不由面板检测或管理。卸载程序会删除本应用写入的 Run 值和启动批准标记，包括由面板在安装器最初未勾选自启动时创建的条目。

## 命令行（CLI）

Windows 包同时提供 `phonelock-cli.exe` 控制台版（位于安装目录，与 `PhoneLock.exe` 共享 `_internal` 依赖；名称带 `-cli` 以避免与 GUI 可执行文件在 Windows 不区分大小写的文件系统上冲突）：

```powershell
phonelock-cli.exe status        # 查看已配对手机、当前目标与在线状态
phonelock-cli.exe lock          # 立即锁定当前目标手机
phonelock-cli.exe swipe         # 触发一次下滑
phonelock-cli.exe boss          # 老板键：回桌面；在桌面时返回上一个应用
phonelock-cli.exe --version
```

- 从源码运行时使用 `python -m phonelock status` 等命令。
- 输出在重定向/管道场景下使用 UTF-8；在旧版控制台如出现乱码，可先执行 `chcp 65001`。
- CLI 不显示托盘；在 GUI 运行时执行 `status` 会共享 UDP 发现端口并短暂监听，不会退出 GUI。

## 卸载

- 在“设置 → 应用 → 已安装的应用”或开始菜单中运行“卸载 PhoneLock”。安装器会移除程序文件、开始菜单/桌面快捷方式和本应用的自启动项（包括通过面板创建的条目）。
- 卸载时的确认框会按当前界面语言显示中文或英文，并询问是否同时删除 `%LOCALAPPDATA%\PhoneLock`（配置与配对数据），默认按钮为“否”。选择“否”将保留数据，重新安装后已配对手机仍可用；选择“是”会删除配对密钥，所有手机都需要重新配对。静默卸载（如 `unins000.exe /VERYSILENT`）同样保留数据。

## 故障排查

| 现象 | 处理 |
| --- | --- |
| 附近找不到手机 | 确认同一局域网且未开启 AP 隔离/访客网络；允许 PhoneLock 通过专用网络防火墙；改用“手动 IP…”；检查手机端服务是否在后台运行。 |
| 首次启动防火墙提示被误拒绝 | 在 Windows 防火墙允许应用中放行，或重新安装/运行后重试；手动 IP 不依赖自动发现。 |
| 托盘没有图标 | 查询 Windows 11 隐藏图标区（“^”），在任务栏设置中固定 PhoneLock；确认没有其他安全软件拦截托盘。 |
| 快捷键显示被占用 | 关闭占用组合的软件后点“重试”，或点击“修改”换一个组合。`Win+L`、`Ctrl+Alt+Del` 等系统组合不能使用。 |
| 快捷键不生效 | 确认应用正在运行、没有停在 UAC/锁屏界面；检查是否选用了 AltGr 冲突组合；查看 `%LOCALAPPDATA%\PhoneLock\logs\desktop.log`。 |
| 手机能手动 IP 连接但看不到在线 | 发现依赖 UDP 53319 的广播/组播和防火墙专用网络放行；手动 IP 只保证配对和之后使用已保存地址发起控制。 |
| 配对后重启电脑要重新配对 | 检查 `%LOCALAPPDATA%\PhoneLock\trust.json` 是否存在且当前 Windows 用户有读写权限，以及卸载时是否选择了删除数据。 |
| 怀疑数据泄露 | `trust.json` 含配对密钥，请勿分享该目录或日志给他人；需要重置时退出应用后删除 `%LOCALAPPDATA%\PhoneLock`。 |

## 从源码构建（开发者）

环境：Windows x64、Python 3.12、PowerShell 5.1+；安装 Inno Setup 6（或设置 `ISCC_PATH` 指向 `ISCC.exe`）。

```powershell
python -m pip install -e ".[dev,windows-build]"
python -m pytest -q
powershell -ExecutionPolicy Bypass -File .\scripts\build_windows.ps1 -Version 1.0.6
```

- 构建产物在 `dist/`：`PhoneLock-Setup-<版本>-x64.exe` 与 `PhoneLock-<版本>-windows-x64.zip`。
- 仅构建便携包可加 `-SkipInstaller`；只重跑打包可加 `-SkipTests -SkipInstaller`。
- 设置环境变量 `PHONELOCK_SKIP_INSTALL=1` 可跳过脚本内的 `pip install`。
- 自动构建由 GitHub Actions 的 `Windows CI`（每次推送/PR 运行测试）和 `Release` 工作流的 `windows` 任务（打标签时生成并上传安装包）完成。
- 从源码运行 `scripts/build_windows.ps1` 时，若未设置 `PHONELOCK_SIGN_PFX`，脚本会警告并生成未签名产物；Windows 可能提示“未知发布者”，用户可点击“更多信息 → 仍要运行”。如需签名，将 PFX 证书路径、密码分别放入环境变量 `PHONELOCK_SIGN_PFX`、`PHONELOCK_SIGN_PFX_PASSWORD`（可选 `PHONELOCK_SIGNTOOL` 指定 `signtool.exe`、`PHONELOCK_SIGN_TIMESTAMP_URL` 指定时间戳服务）；脚本会在打包前对 `PhoneLock.exe`、`phonelock-cli.exe` 做 SHA-256 签名与 `/pa` 校验，编译后再对安装器签名与校验。签名或校验失败时构建会中止。
- GitHub Actions 发布可在仓库 Secrets 设置 `WINDOWS_SIGN_PFX_BASE64`（PFX 证书的 Base64 内容）和 `WINDOWS_SIGN_PFX_PASSWORD`；未配置时会构建未签名产物并在日志中注明。证书需要自行向受信任的证书颁发机构申请，签名验证会检查系统信任链；测试用自签名证书不会消除 SmartScreen 警告。
- 安装器界面文案位于 `packaging/windows/phonelock.iss`，简体中文系统消息来自仓库内的 `packaging/windows/ChineseSimplified.isl`（Inno Setup 官方仓库的社区维护翻译，文件头保留维护者信息）。如翻译文件损坏或缺失，构建脚本会在编译前直接报错。
