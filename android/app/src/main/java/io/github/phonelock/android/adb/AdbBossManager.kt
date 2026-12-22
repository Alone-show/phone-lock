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
    )

    private const val PREFS = "adb_boss"
    private const val KEY_CERT = "cert"
    private const val KEY_KEY = "key"
    private const val KEY_PAIRED = "paired"
    private const val KEY_CONNECT_PORT = "connect_port"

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
        _state.value = State(paired = true, pairing = false)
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
