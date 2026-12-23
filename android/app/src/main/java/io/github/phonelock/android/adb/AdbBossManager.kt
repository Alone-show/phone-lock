package io.github.phonelock.android.adb

import android.content.ComponentName
import android.content.Context
import android.content.SharedPreferences
import android.util.Base64
import com.flyfishxu.kadb.Kadb
import com.flyfishxu.kadb.cert.KadbCert
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.runBlocking
import java.util.concurrent.Semaphore

/**
 * Optional loopback-ADB path for the boss key. The app pairs its own ADB key with Android's
 * Wireless Debugging service and uses the resulting shell to launch the remembered package.
 * The accessibility path and the recent-apps fallback remain the default when ADB is unavailable.
 */
object AdbBossManager {
    data class State(
        val paired: Boolean = false,
        val pairing: Boolean = false,
        val message: String = "",
        val commandsEnabled: Boolean = false,
    )

    enum class ShellStatus {
        COMPLETED,
        ADB_REQUIRED,
        BUSY,
        TIMEOUT,
        EXECUTION_ERROR,
    }

    data class ShellResult(val status: ShellStatus, val exitCode: Int = -1)

    private const val PREFS = "adb_boss"
    private const val KEY_CERT = "cert"
    private const val KEY_KEY = "key"
    private const val KEY_PAIRED = "paired"
    private const val KEY_CONNECT_PORT = "connect_port"
    private const val KEY_COMMANDS_ENABLED = "commands_enabled"
    private const val COMMAND_TIMEOUT_MS = 20_000L
    private const val MAX_CONCURRENT_COMMANDS = 3

    private val commandSlots = Semaphore(MAX_CONCURRENT_COMMANDS)

    private val _state = MutableStateFlow(State())
    val state: StateFlow<State> = _state.asStateFlow()

    private lateinit var appContext: Context
    private val prefs: SharedPreferences
        get() = appContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    @Synchronized
    fun init(context: Context) {
        if (::appContext.isInitialized) return
        appContext = context.applicationContext
        _state.value = State(
            paired = prefs.getBoolean(KEY_PAIRED, false),
            commandsEnabled = prefs.getBoolean(KEY_COMMANDS_ENABLED, false),
        )
    }

    fun setPairing(pairing: Boolean, message: String = "") {
        _state.value = _state.value.copy(pairing = pairing, message = message)
    }

    fun markPaired(connectPort: Int) {
        prefs.edit()
            .putBoolean(KEY_PAIRED, true)
            .putInt(KEY_CONNECT_PORT, connectPort)
            .apply()
        _state.value = State(
            paired = true,
            pairing = false,
            commandsEnabled = _state.value.commandsEnabled,
        )
    }

    fun setCommandsEnabled(enabled: Boolean) {
        if (!::appContext.isInitialized) return
        prefs.edit().putBoolean(KEY_COMMANDS_ENABLED, enabled).apply()
        _state.value = _state.value.copy(commandsEnabled = enabled)
    }

    fun markError(message: String) {
        _state.value = _state.value.copy(pairing = false, message = message)
    }

    @Synchronized
    fun ensureKey(): Boolean {
        if (!::appContext.isInitialized) return false
        val cert = prefs.getString(KEY_CERT, null)
        val key = prefs.getString(KEY_KEY, null)
        if (cert != null && key != null) {
            try {
                KadbCert.set(
                    Base64.decode(cert, Base64.NO_WRAP),
                    Base64.decode(key, Base64.NO_WRAP),
                )
                return true
            } catch (exc: Exception) {
                prefs.edit().remove(KEY_CERT).remove(KEY_KEY).apply()
            }
        }
        return try {
            val (generatedCert, generatedKey) = KadbCert.get()
            prefs.edit()
                .putString(KEY_CERT, Base64.encodeToString(generatedCert, Base64.NO_WRAP))
                .putString(KEY_KEY, Base64.encodeToString(generatedKey, Base64.NO_WRAP))
                .apply()
            true
        } catch (exc: Exception) {
            markError("无法生成本地 ADB 密钥：${exc.message ?: exc.javaClass.simpleName}")
            false
        }
    }

    fun connectPort(): Int = if (::appContext.isInitialized) {
        prefs.getInt(KEY_CONNECT_PORT, 0)
    } else {
        0
    }

    /**
     * Blocking; call from a worker thread. Returns true only when the shell reported success.
     */
    fun startPackage(packageName: String): Boolean {
        if (!::appContext.isInitialized) return false
        if (!_state.value.paired || !ensureKey()) return false
        val component = resolveLaunchComponent(packageName) ?: return false
        val command = "am start --user 0 -n ${component.flattenToShortString()}"

        val cachedPort = connectPort()
        if (cachedPort > 0 && tryStart(cachedPort, command)) return true

        val discovered = runBlocking {
            AdbNsd.discoverPort(appContext, AdbNsd.CONNECT_SERVICE, 1_500)
        }
        if (discovered != null && discovered != cachedPort && tryStart(discovered, command)) {
            prefs.edit().putInt(KEY_CONNECT_PORT, discovered).apply()
            return true
        }
        return false
    }

    /**
     * Runs a user-defined script through the same authenticated loopback ADB shell.
     * The script is transported as Base64 so quotes and newlines survive the ADB shell layer.
     * Call from a worker thread. Output is intentionally discarded to bound memory use.
     */
    fun runScript(script: String): ShellResult {
        if (!::appContext.isInitialized) return ShellResult(ShellStatus.ADB_REQUIRED)
        if (!_state.value.paired || !ensureKey()) return ShellResult(ShellStatus.ADB_REQUIRED)
        if (!commandSlots.tryAcquire()) return ShellResult(ShellStatus.BUSY)
        var connected = false
        try {
            val encoded = Base64.encodeToString(script.toByteArray(Charsets.UTF_8), Base64.NO_WRAP)
            val command = "sh -c \"\$(printf %s '$encoded' | base64 -d)\" >/dev/null 2>&1"
            val cachedPort = connectPort()
            // Wireless debugging assigns a new connect port whenever the user toggles it,
            // so prefer the currently advertised port over the cached one.
            val discovered = runBlocking {
                AdbNsd.discoverPort(appContext, AdbNsd.CONNECT_SERVICE, 1_500)
            }
            var kadb: Kadb? = null
            for (port in listOfNotNull(discovered, cachedPort.takeIf { it > 0 }).distinct()) {
                kadb = tryConnect(port)
                if (kadb != null) {
                    if (port != cachedPort) {
                        prefs.edit().putInt(KEY_CONNECT_PORT, port).apply()
                    }
                    break
                }
            }
            if (kadb == null) return ShellResult(ShellStatus.ADB_REQUIRED)
            connected = true
            return kadb.use { connection ->
                val executionStarted = System.nanoTime()
                try {
                    val response = connection.shell(command)
                    val code = response.exitCode
                    if (code == 0) {
                        ShellResult(ShellStatus.COMPLETED, 0)
                    } else {
                        ShellResult(ShellStatus.COMPLETED, code.coerceIn(1, 255))
                    }
                } catch (exc: Exception) {
                    val elapsedMs = (System.nanoTime() - executionStarted) / 1_000_000L
                    if (isTimeout(exc) || elapsedMs >= COMMAND_TIMEOUT_MS - 500) {
                        ShellResult(ShellStatus.TIMEOUT)
                    } else {
                        ShellResult(ShellStatus.EXECUTION_ERROR)
                    }
                }
            }
        } catch (exc: Exception) {
            val status = when {
                isTimeout(exc) -> ShellStatus.TIMEOUT
                connected -> ShellStatus.EXECUTION_ERROR
                else -> ShellStatus.ADB_REQUIRED
            }
            return ShellResult(status)
        } finally {
            commandSlots.release()
        }
    }

    /**
     * Establishes a connection before any command is sent. A failed connection is safe to retry
     * on a rediscovered port; once connected, runScript never retries.
     */
    private fun tryConnect(port: Int): Kadb? = try {
        Kadb.create(
            "127.0.0.1",
            port,
            connectTimeout = 1_000,
            socketTimeout = COMMAND_TIMEOUT_MS.toInt(),
        )
    } catch (exc: Exception) {
        null
    }

    private fun isTimeout(exc: Throwable): Boolean {
        var current: Throwable? = exc
        var depth = 0
        while (current != null && depth < 8) {
            if (current is java.net.SocketTimeoutException) return true
            if (current.message?.contains("timeout", ignoreCase = true) == true) return true
            current = current.cause
            depth++
        }
        return false
    }

    private fun tryStart(port: Int, command: String): Boolean = try {
        Kadb.create(
            "127.0.0.1",
            port,
            connectTimeout = 1_000,
            socketTimeout = 1_000,
        ).use { kadb ->
            val response = kadb.shell(command)
            val text = response.allOutput
            response.exitCode == 0 &&
                !text.contains("Error:", ignoreCase = true) &&
                !text.contains("Exception", ignoreCase = true)
        }
    } catch (exc: Exception) {
        false
    }

    private fun resolveLaunchComponent(packageName: String): ComponentName? {
        val manager = appContext.packageManager
        val launchIntent = manager.getLaunchIntentForPackage(packageName) ?: return null
        launchIntent.component?.let { return it }
        val resolved = manager.resolveActivity(launchIntent, 0) ?: return null
        return ComponentName(resolved.activityInfo.packageName, resolved.activityInfo.name)
    }
}
