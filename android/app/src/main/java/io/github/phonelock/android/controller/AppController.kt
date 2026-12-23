package io.github.phonelock.android.controller

import android.app.Application
import android.os.Build
import android.provider.Settings
import io.github.phonelock.android.admin.AndroidDeviceLocker
import io.github.phonelock.android.adb.AdbBossManager
import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.DeviceIdentity
import io.github.phonelock.android.core.DiscoveredPeer
import io.github.phonelock.android.core.PairingOutcome
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.core.ProtocolValidation
import io.github.phonelock.android.data.PairedPeer
import io.github.phonelock.android.data.PairingStore
import io.github.phonelock.android.net.NetworkRuntime
import io.github.phonelock.android.net.CommandDeviceState
import io.github.phonelock.android.service.AndroidGesturePerformer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.UUID
import java.util.concurrent.atomic.AtomicLong

data class UiMessage(val id: Long, val text: String, val isError: Boolean)

/** Process-wide state shared by the foreground service and the single activity. */
class AppController(private val app: Application) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val prefs = app.getSharedPreferences(PREFS_NAME, android.content.Context.MODE_PRIVATE)
    private val store = PairingStore(prefs)
    private val messageIds = AtomicLong(0)

    val prompts = PairingPromptManager()
    val identity: DeviceIdentity = loadIdentity()

    private val _paired = MutableStateFlow(store.all())
    val paired: StateFlow<List<PairedPeer>> = _paired.asStateFlow()

    private val _nearby = MutableStateFlow<List<DiscoveredPeer>>(emptyList())
    val nearby: StateFlow<List<DiscoveredPeer>> = _nearby.asStateFlow()

    private val _computerOnline = MutableStateFlow(false)
    val computerOnline: StateFlow<Boolean> = _computerOnline.asStateFlow()

    private val _fingerprintMode = MutableStateFlow(prefs.getBoolean(KEY_FINGERPRINT_MODE, false))
    val fingerprintMode: StateFlow<Boolean> = _fingerprintMode.asStateFlow()

    private val _prompt = prompts.prompt
    val prompt: StateFlow<PairingPromptManager.Prompt?> = _prompt

    private val _message = MutableStateFlow<UiMessage?>(null)
    val message: StateFlow<UiMessage?> = _message.asStateFlow()

    private val _serviceRunning = MutableStateFlow(false)
    val serviceRunning: StateFlow<Boolean> = _serviceRunning.asStateFlow()

    private val _appVisible = MutableStateFlow(false)
    val appVisible: StateFlow<Boolean> = _appVisible.asStateFlow()

    @Volatile
    private var runtime: NetworkRuntime? = null
    private var peerCollection: Job? = null

    val serviceDesired: Boolean
        get() = prefs.getBoolean(KEY_SERVICE_ENABLED, false)

    fun setAppVisible(visible: Boolean) {
        _appVisible.value = visible
        if (!visible) {
            // A pairing dialog can only be answered while the app is actually in the foreground.
            prompts.cancelPending()
        }
    }

    fun setServiceDesired(enabled: Boolean) {
        prefs.edit().putBoolean(KEY_SERVICE_ENABLED, enabled).commit()
    }

    fun setFingerprintMode(enabled: Boolean) {
        prefs.edit().putBoolean(KEY_FINGERPRINT_MODE, enabled).commit()
        _fingerprintMode.value = enabled
    }

    /**
     * Called by the foreground service after it has posted its notification. Binds TCP 53320
     * and UDP 53319; throws only for a TCP failure. Returns a discovery warning, if any.
     */
    @Synchronized
    fun startRuntime(): String? {
        if (runtime != null) return null
        val created = NetworkRuntime(
            identity = identity,
            promptManager = prompts,
            store = store,
            deviceState = AndroidDeviceLocker(app) {
                prefs.getBoolean(KEY_FINGERPRINT_MODE, false)
            },
            gestureState = AndroidGesturePerformer(app),
            commandState = object : CommandDeviceState {
                override fun commandsEnabled(): Boolean = AdbBossManager.state.value.commandsEnabled

                override fun runScript(script: String): AdbBossManager.ShellResult =
                    AdbBossManager.runScript(script)
            },
            isAppVisible = { _appVisible.value },
            onPairingOutcome = { outcome -> handlePairingOutcome(outcome) },
            onIncomingPairingRejected = { reason -> handleIncomingRejected(reason) },
        )
        val warning = try {
            created.start()
        } catch (exc: Exception) {
            created.stop()
            throw exc
        }
        runtime = created
        peerCollection = scope.launch {
            created.peers.collect {
                _nearby.value = it
                refreshComputerOnline()
            }
        }
        _serviceRunning.value = true
        if (warning != null) postMessage(warning, isError = true)
        return warning
    }

    @Synchronized
    fun stopRuntime() {
        val current = runtime
        runtime = null
        peerCollection?.cancel()
        peerCollection = null
        current?.stop()
        prompts.cancelPending()
        _nearby.value = emptyList()
        refreshComputerOnline()
        _serviceRunning.value = false
    }

    fun reportServiceFailure(text: String) {
        _serviceRunning.value = false
        postMessage(text, isError = true)
    }

    fun initiatePairing(peer: DiscoveredPeer) {
        val current = runtime
        if (current == null || !_serviceRunning.value) {
            postMessage("请先开启锁屏服务，再与附近电脑配对", isError = true)
            return
        }
        if (!_appVisible.value) {
            postMessage("配对时请将应用保持在前台", isError = true)
            return
        }
        if (peer.kind != Protocol.KIND_PC) {
            postMessage("只能与电脑配对", isError = true)
            return
        }
        if (!current.tryBeginOutgoingPairing()) {
            postMessage("正在配对中，请稍候", isError = true)
            return
        }
        scope.launch {
            try {
                // The pairing outcome is delivered through the PairingSession callback.
                current.initiatePairing(peer)
            } catch (exc: CancellationException) {
                // Service stopped during pairing: the prompt was cleared and nothing was saved.
            } catch (exc: Exception) {
                postMessage("配对失败，未保存配对信息", isError = true)
            } finally {
                current.endOutgoingPairing()
            }
        }
    }

    fun resolvePairingPrompt(id: String, accept: Boolean): Boolean = prompts.resolve(id, accept)

    fun unpair(peer: PairedPeer) {
        if (store.remove(peer.deviceId)) {
            _paired.value = store.all()
            refreshComputerOnline()
            postMessage("已解除与“${peer.name}”的配对", isError = false)
        } else {
            postMessage("解除配对失败，请重试", isError = true)
        }
    }

    fun consumeMessage(id: Long) {
        if (_message.value?.id == id) _message.value = null
    }

    private fun handlePairingOutcome(outcome: PairingOutcome) {
        when (outcome) {
            is PairingOutcome.Success -> {
                val peer = PairedPeer(
                    deviceId = outcome.peer.deviceId,
                    name = outcome.peer.name,
                    kind = outcome.peer.kind,
                    pairKeyBase64 = Base64Codec.encode(outcome.pairKey),
                )
                if (store.upsert(peer)) {
                    _paired.value = store.all()
                    refreshComputerOnline()
                    postMessage("已与“${outcome.peer.name}”配对", isError = false)
                } else {
                    postMessage("配对校验成功，但保存配对信息失败，请重试", isError = true)
                }
            }
            is PairingOutcome.Failure -> postMessage(pairingErrorText(outcome.error), isError = true)
        }
    }

    private fun handleIncomingRejected(reason: String) {
        val text = when (reason) {
            "not_available" -> "应用不在前台，已拒绝电脑的配对请求"
            "busy" -> "正在配对中，已拒绝新的配对请求"
            else -> "已拒绝电脑的配对请求"
        }
        postMessage(text, isError = true)
    }

    private fun pairingErrorText(code: String): String = when (code) {
        "timeout" -> "配对超时，未保存配对信息"
        "declined" -> "已取消配对，未保存"
        "peer_declined" -> "电脑拒绝了配对，未保存"
        "not_available" -> "配对未完成：应用需保持在前台且对方可用，未保存"
        "busy" -> "正在配对或对方正忙，未保存"
        "auth_failed" -> "配对校验失败，未保存配对信息"
        "protocol_error" -> "配对失败（协议不匹配），未保存"
        "closed" -> "连接已断开，未保存配对信息"
        "unreachable" -> "无法连接该电脑，未保存"
        "self_pair" -> "不能与本机配对"
        else -> "配对失败，未保存配对信息"
    }

    private fun postMessage(text: String, isError: Boolean) {
        _message.value = UiMessage(messageIds.incrementAndGet(), text, isError)
    }

    private fun refreshComputerOnline() {
        val onlineIds = _nearby.value
            .asSequence()
            .filter { it.kind == Protocol.KIND_PC }
            .map { it.deviceId }
            .toSet()
        _computerOnline.value = _paired.value.any { it.deviceId in onlineIds }
    }

    private fun loadIdentity(): DeviceIdentity {
        val stored = prefs.getString(KEY_DEVICE_ID, null)
        val deviceId = if (ProtocolValidation.validDeviceId(stored)) {
            stored as String
        } else {
            ("phone-" + UUID.randomUUID().toString()).also { generated ->
                prefs.edit().putString(KEY_DEVICE_ID, generated).commit()
            }
        }
        val systemName = try {
            Settings.Global.getString(app.contentResolver, Settings.Global.DEVICE_NAME)
        } catch (exc: Exception) {
            null
        }
        val rawName = systemName?.takeIf { it.isNotBlank() }
            ?: Build.MODEL?.takeIf { it.isNotBlank() }
            ?: "Android 手机"
        val name = ProtocolValidation.clipName(rawName)
        return DeviceIdentity(deviceId, name, Protocol.KIND_PHONE, Protocol.CONTROL_PORT).validated()
    }

    companion object {
        const val PREFS_NAME = "phonelock"
        const val KEY_SERVICE_ENABLED = "service_enabled"
        const val KEY_FINGERPRINT_MODE = "fingerprint_mode"
        private const val KEY_DEVICE_ID = "device_id"
    }
}
