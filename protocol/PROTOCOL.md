# PhoneLock 局域网协议（v1）

PhoneLock 让已配对的电脑请求手机立即锁屏、下滑一次或执行自定义脚本。协议不依赖账号或云服务；自定义脚本由手机内已经与无线调试配对的回环 ADB 执行。

## 1. 传输与帧

- 发现：UDP 端口 `53319`，组播组 `224.0.0.167`，同时发往各 IPv4 接口的广播地址。
- 控制：TCP 端口 `53320`。配对、锁屏、手势和自定义脚本都用这个端口；每台设备都监听它。
- 所有 TCP 消息采用同一帧格式：`4 字节大端无符号长度 N` + `N 字节 UTF-8 JSON`。`1 <= N <= 65536`。JSON 顶层必须是对象。
- 所有消息都有 `"v": 1` 和 `"type"`。`v` 不匹配、类型未知、帧过大或 JSON 非法时直接断开。未知字段忽略。
- 字符串为 UTF-8。二进制字段用标准 Base64（带 `=` 填充）。
- 长度限制：`device_id` 1–64 个字符，字符集 `[A-Za-z0-9._-]`；`name` 原值不超过 64 个 UTF-8 字节；`kind` 只能是 `pc` 或 `phone`；随机数、`request_id`、`nonce` 固定 16 字节；端口 1–65535。
- 每次连接只处理一个配对、一次锁屏请求、一次手势请求或一次自定义脚本请求，结束后关闭。

## 2. 发现消息（UDP）

每台设备每隔约 2 秒广播：

```json
{"v":1,"type":"announce","device_id":"<id>","name":"<显示名>","kind":"pc","port":53320}
```

接收方用 UDP 源地址作为设备 IP，忽略自己的 `device_id`，按 `device_id` 去重。公告只用于显示“附近设备”和更新地址，**不能作为身份凭据**。连续约 8 秒收不到公告即视为离线。

## 3. 字节拼接

定义 `lp(x) = uint32be(len(x)) || x`，其中字符串先按 UTF-8 转成字节。所有标签都是 ASCII。

## 4. 配对

TCP 客户端是“发起方”，服务端是“响应方”。双方都可以发起。双方先各自生成一次性的 P-256（secp256r1）密钥对。

### 4.1 消息

发起方发送 `pair_hello`，响应方回复 `pair_hello`（响应方不可用时回复 `pair_reject`）：

```json
{"v":1,"type":"pair_hello","device_id":"...","name":"...","kind":"pc",
 "eph_pub":"<SubjectPublicKeyInfo DER 的 Base64>","nonce":"<16 字节随机数的 Base64>"}
```

任一方拒绝/取消时发送：

```json
{"v":1,"type":"pair_reject","reason":"declined"}
```

`reason` 供显示用，常见值：`declined`、`not_available`、`busy`、`protocol_error`。收到拒绝的一方必须停止并丢弃本次配对材料。

双方用户确认后，各自发送：

```json
{"v":1,"type":"pair_confirm","mac":"<Base64>"}
```

### 4.2 计算

设发起方 `hello` 为 `I`，响应方 `hello` 为 `R`，顺序固定：

```
T = "phonelock/v1/pair" ||
    lp(I.device_id) || lp(I.name) || lp(I.kind) || lp(I.eph_pub) || lp(I.nonce) ||
    lp(R.device_id) || lp(R.name) || lp(R.kind) || lp(R.eph_pub) || lp(R.nonce)

Z = P-256 ECDH(I.eph_priv, R.eph_pub) = P-256 ECDH(R.eph_priv, I.eph_pub)   // 32 字节 x 坐标
salt = I.nonce || R.nonce
PRK = HKDF-Extract(SHA-256, salt, Z)

pair_key = HKDF-Expand(SHA-256, PRK, "phonelock/v1/pair-key", 32)
sas_raw  = HKDF-Expand(SHA-256, PRK, "phonelock/v1/sas" || SHA-256(T), 8)
sas      = (uint32be(sas_raw[0:4]) mod 1000000)，十进制左补零到 6 位

confirm_mac = HMAC-SHA256(pair_key, "phonelock/v1/confirm" || lp(SHA-256(T)))
```

两个 `pair_hello` 中的公钥必须是 P-256 曲线上的有效点，长度不得超过 512 字节。双方计算出的 6 位 `sas` 必须相同，且两端用户各自在自己的界面上看到这个码并点“确认”。在收到对方 `pair_confirm` 并用常量时间比较验证 `confirm_mac` 之前，不得保存 `pair_key`。`sas` 与 `pair_key` 都不写入日志。

配对成功时保存：对方 `device_id`、显示名、`kind`、`pair_key`。同一对设备重新配对时替换旧密钥。

### 4.3 会话时序与超时

1. 发起方连接并发送 `pair_hello`；响应方验证后回复自己的 `pair_hello`。
2. 双方计算 `Z`、`pair_key`、`sas`，显示确认界面。两端都必须在看到相同的 `sas` 后由用户显式确认。
3. 任一方本地拒绝、会话超过 60 秒、或收到 `pair_reject`：发送/处理拒绝并丢弃材料。
4. 双方确认后各自发送 `pair_confirm`，然后读取对方的 `pair_confirm` 或 `pair_reject`。验证通过才保存；收到拒绝或校验失败则不保存。
5. 一次配对会话结束后关闭连接。配对失败不得留下半条信任记录。

响应方若当前不允许配对（例如手机 App 不在前台），在读完 `pair_hello` 后回复 `pair_reject`、`reason=not_available`，不发送自己的 `hello`。

## 5. 锁屏

只有电脑向手机发起。设配对密钥为 `pair_key`，目标记录为 `(pc_id, phone_id)`。每次请求使用新的 16 字节 `request_id` 和手机生成的 16 字节 `nonce`。

1. 电脑连接手机并发送：
   ```json
   {"v":1,"type":"lock_begin","pc_id":"...","phone_id":"...","request_id":"<b64>"}
   ```
2. 手机按 `pc_id` 查配对记录，并确认 `phone_id` 是自己。未知或不匹配时回复 `lock_reject`（`reason=unknown_peer`）并关闭。否则保存本次 `request_id`，生成随机 `nonce` 并回复：
   ```json
   {"v":1,"type":"lock_challenge","request_id":"<b64>","nonce":"<b64>"}
   ```
3. 电脑计算并发送：
   ```json
   {"v":1,"type":"lock_commit","request_id":"<b64>","tag":"<b64>"}
   ```
   其中：
   ```
   tag = HMAC-SHA256(pair_key,
       "phonelock/v1/lock" || lp(pc_id) || lp(phone_id) || lp(request_id) || lp(nonce))
   ```
4. 手机用常量时间比较验证 `tag`。不通过就关闭连接，不执行锁屏，也不返回带签名的结果（避免给猜测者反馈）。通过后：
   - 先检查设备管理员已激活且系统已设置安全锁屏；否则返回 `admin_required` 或 `insecure_lock`。
   - 调用系统锁屏（Android `DevicePolicyManager.lockNow()`）。抛异常返回 `system_denied`；成功返回 `locked`。
   - 回复：
     ```json
     {"v":1,"type":"lock_result","request_id":"<b64>","status":"locked","tag":"<b64>"}
     ```
     ```
     result_tag = HMAC-SHA256(pair_key,
         "phonelock/v1/result" || lp(pc_id) || lp(phone_id) || lp(request_id) || lp(nonce) || lp(status))
     ```
5. 电脑验证 `request_id` 和 `result_tag`。只有 `status == "locked"` 且 HMAC 正确才算成功。其它带正确 HMAC 的状态是明确的失败原因。连接失败、超时、没有收到结果或 HMAC 不正确都算“未确认”，界面不得显示成功。

`nonce` 每次连接重新生成、连接结束即失效，因此不需要比较两端时钟。服务端可以对异常请求限速并在超时后断开。

## 6. 设备动作（短视频下滑 / 老板键）

只有电脑向手机发起。它和锁屏共用 `pair_key`、TCP 53320 与配对流程，但使用独立的 HMAC 标签，锁屏的 `lock_commit` 不能重放到动作请求上。

1. 电脑发送：
   ```json
   {"v":1,"type":"gesture_begin","pc_id":"...","phone_id":"...",
    "request_id":"<b64>","gesture":"swipe_up"}
   ```
   `gesture` 支持两个值：
   - `swipe_up`：手指从屏幕下方滑到上方，对应短视频的“下一个”。
   - `boss_toggle`：老板键。手机在普通 App 里时记录最近一个可启动 App 的包名并回桌面；已在桌面时，打开最近任务并点击最上层卡片返回。返回只依赖最近一个可启动 App 的包名，不读取屏幕内容。
2. 手机查配对记录并确认 `phone_id` 是自己；未知/不匹配时回复 `gesture_reject`（`reason=unknown_peer`）。否则生成随机 `nonce` 并回复：
   ```json
   {"v":1,"type":"gesture_challenge","request_id":"<b64>","nonce":"<b64>"}
   ```
3. 电脑计算并发送：
   ```json
   {"v":1,"type":"gesture_commit","request_id":"<b64>","tag":"<b64>"}
   ```
   ```
   tag = HMAC-SHA256(pair_key,
       "phonelock/v1/gesture" || lp(pc_id) || lp(phone_id) ||
       lp(request_id) || lp(nonce) || lp(gesture))
   ```
4. 手机常量时间验证 `tag`。不通过就关闭连接，不执行手势，也不返回带签名的结果。通过后检查可选的“兼容”无障碍服务：
   - 服务未连接：`accessibility_required`；
   - `swipe_up`：系统没有完成手势为 `gesture_failed`，完成为 `swiped`；
   - `boss_toggle`：回桌面成功为 `went_home`，恢复 App 成功为 `resumed`；没有可返回的 App 为 `no_previous_app`；启动失败为 `launch_failed`；系统没有执行回桌面为 `action_failed`。
   回复：
   ```json
   {"v":1,"type":"gesture_result","request_id":"<b64>","gesture":"swipe_up",
    "status":"swiped","tag":"<b64>"}
   ```
   ```
   result_tag = HMAC-SHA256(pair_key,
       "phonelock/v1/gesture-result" || lp(pc_id) || lp(phone_id) ||
       lp(request_id) || lp(nonce) || lp(gesture) || lp(status))
   ```
5. 电脑验证 `request_id`、`gesture` 和 `result_tag`。`swipe_up` 只有 `status == "swiped"` 且 HMAC 正确才算成功；`boss_toggle` 只有 `went_home` 或 `resumed` 且 HMAC 正确才算成功。

下滑通过 Android 无障碍服务 `dispatchGesture` 执行；该服务不读取窗口内容。手势只能在手机屏幕点亮且位于短视频界面时产生预期效果，否则可能返回 `gesture_failed` 或滑到别的位置。老板键需要无障碍服务保持连接，手机只记录最近一个可启动 App 的包名；返回时通过最近任务卡片，具体界面由手机厂商的桌面决定。

## 7. 自定义命令（回环 ADB）

这是 v1 中新增的消息类型，只有已配对电脑能发起。手机端必须同时满足：用户在手机 App 中显式开启“允许电脑执行自定义脚本”（默认关闭），且回环 ADB 已完成配对并可用。旧版手机不认识 `command_begin`，会直接断开，因此电脑端不能仅凭没有响应判断手机版本。命令不会回退到无障碍服务。

1. 电脑连接手机并发送：
   ```json
   {"v":1,"type":"command_begin","pc_id":"...","phone_id":"...",
    "request_id":"<b64>","script":"<脚本原文 UTF-8 的 Base64>"}
   ```
   脚本原始字节最多 8192 字节，必须是非空、非全空白的 UTF-8，且不得含 NUL；名称、快捷键和脚本配置只保存在电脑端。手机按 `pc_id` 查配对记录并确认 `phone_id` 是自己，否则回复 `command_reject`（`reason=unknown_peer`）；其它不可用原因只在验证成功后返回签名的 `command_result`。
2. 手机生成新的 16 字节 `nonce`，回复：
   ```json
   {"v":1,"type":"command_challenge","request_id":"<b64>","nonce":"<b64>"}
   ```
3. 电脑发送：
   ```json
   {"v":1,"type":"command_commit","request_id":"<b64>","tag":"<b64>"}
   ```
   ```
   script_hash = SHA-256(script 原始 UTF-8 字节)
   tag = HMAC-SHA256(pair_key,
       "phonelock/v1/command" || lp(pc_id) || lp(phone_id) ||
       lp(request_id) || lp(nonce) || lp(script_hash))
   ```
4. 手机用常量时间比较验证 `tag`，不通过则关闭连接，不执行脚本，也不返回带签名的结果。通过后依次检查脚本开关和回环 ADB，再由手机用 shell 执行。执行结果只包含状态和退出码；脚本的 stdout/stderr 不进入协议，避免大输出拖垮应用或把敏感内容发回网络。不同状态对应如下：

   | status | exit_code | 含义 |
   | --- | --- | --- |
   | `ok` | `0` | 脚本成功结束 |
   | `failed` | `1..255` | 脚本以非零状态结束 |
   | `commands_disabled` | `-1` | 手机未允许自定义脚本 |
   | `adb_required` | `-1` | 回环 ADB 未配对或无线调试不可用 |
   | `busy` | `-1` | 同时执行的脚本达到手机端上限 |
   | `timeout` | `-1` | 手机执行超时，脚本可能已经执行了一部分 |
   | `execution_error` | `-1` | 已连接 ADB，但无法完成 shell 执行 |

   手机回复：
   ```json
   {"v":1,"type":"command_result","request_id":"<b64>",
    "status":"ok","exit_code":0,"tag":"<b64>"}
   ```
   ```
   result_tag = HMAC-SHA256(pair_key,
       "phonelock/v1/command-result" || lp(pc_id) || lp(phone_id) ||
       lp(request_id) || lp(nonce) || lp(script_hash) ||
       lp(status) || lp(十进制 exit_code 字符串))
   ```
5. 电脑验证 `request_id`、状态/退出码一致性和 `result_tag`。只有 `status == "ok"` 且 `exit_code == 0` 且签名正确才算成功。脚本可能已经送达手机后发生断线或超时时，状态为“未确认”，不得自动重试，以免重复执行。

锁屏、手势和命令使用各自独立的 HMAC 标签，不能互相重放。脚本不进入发现报文，也不随配对保存。命令内容本身不加密，仍受“只在可信局域网内使用”的边界约束。

## 8. 安全边界

- 威胁模型针对同一局域网内的其他设备。配对码由两端用户核对，用于发现中间人；之后锁屏/手势/命令请求由 `pair_key` 的 HMAC 认证，未配对设备不能触发。
- 不加密发现公告、锁屏或手势报文内容。自定义命令的脚本原文和结果也不加密；自定义脚本是新增的高权限能力，能执行手机端 shell 用户被允许执行的命令。手机必须显式开启开关，且开关只对可信的已配对电脑有意义；不要在不信任的网络中配对，也不要在电脑上填写来自不可信来源的脚本。
- 协议不传输文件、解锁能力或普通文件传输内容；脚本仅从已授权电脑发往手机，手机端不把脚本或输出持久化，也不提供 root 权限。
- 动作使用独立的标签；只有已配对电脑能触发。动作本身不会锁屏或解锁手机。老板键请求不包含、也不返回 App 包名，包名只保存在手机内存中用于一次返回。
- V1 没有前向保密：`pair_key` 一旦泄露，之前抓到的锁屏流量中若含有可重放的挑战，理论上需要同时知道手机每次的新随机数；挑战不会复用。重新配对会替换密钥。
- 协议只使用成熟原语（P-256 ECDH、SHA-256、HKDF-SHA256、HMAC-SHA256），不自定义密码算法。Python 与 Kotlin 实现必须通过同一组 `protocol/test-vectors.json`。
