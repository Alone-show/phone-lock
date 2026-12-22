package io.github.phonelock.android.adb

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.flyfishxu.kadb.Kadb
import io.github.phonelock.android.R
import io.github.phonelock.android.ui.MainActivity
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * One-shot foreground service for Android's Wireless Debugging pairing flow. The pairing code is
 * entered in the app's split-screen keypad while the system pairing dialog stays open.
 */
class AdbPairingService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var pairingJob: Job? = null
    private var codeDeferred: CompletableDeferred<String>? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> startPairing()
            ACTION_PAIR_CODE -> handlePairingCode(intent)
            ACTION_CANCEL -> {
                AdbBossManager.setPairing(false)
                stopForegroundAndSelf()
            }
            else -> stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        AdbBossManager.setPairing(false)
        scope.cancel()
        super.onDestroy()
    }

    private fun startPairing() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            AdbBossManager.markError("无线调试配对需要 Android 11 或更高版本")
            stopSelf()
            return
        }
        val notification = buildNotification("准备 ADB 配对…")
        try {
            ServiceCompat.startForeground(
                this,
                NOTIFICATION_ID,
                notification,
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
                } else {
                    0
                },
            )
        } catch (exc: Exception) {
            AdbBossManager.markError("无法启动 ADB 配对服务：${exc.message ?: exc.javaClass.simpleName}")
            stopSelf()
            return
        }
        if (pairingJob?.isActive == true) return
        AdbBossManager.setPairing(true, "正在配对…")
        val deferred = CompletableDeferred<String>()
        codeDeferred = deferred
        pairingJob = scope.launch {
            try {
                if (!withContext(Dispatchers.IO) { AdbBossManager.ensureKey() }) {
                    error("无法生成 ADB 密钥")
                }
                updateNotification(
                    "打开“无线调试 → 输入配对码配对设备”，在 App 弹窗用数字键输入 6 位配对码",
                )
                val code = withTimeoutOrNull(600_000) { deferred.await() }
                    ?: error("等待配对码超时")
                val port = AdbNsd.discoverPort(this@AdbPairingService, AdbNsd.PAIRING_SERVICE, 20_000)
                    ?: error("没有发现无线调试配对端口，请确认系统配对弹窗仍然打开")
                updateNotification("正在配对无线调试…")
                Kadb.pair("127.0.0.1", port, code)
                updateNotification("配对成功，正在连接 ADB…")
                val connectPort = AdbNsd.discoverPort(this@AdbPairingService, AdbNsd.CONNECT_SERVICE, 15_000)
                    ?: error("没有发现无线调试连接端口")
                val shellOk = withContext(Dispatchers.IO) {
                    try {
                        Kadb.create(
                            "127.0.0.1",
                            connectPort,
                            connectTimeout = 1_500,
                            socketTimeout = 1_500,
                        ).use { kadb -> kadb.shell("id").exitCode == 0 }
                    } catch (exc: Exception) {
                        false
                    }
                }
                if (!shellOk) error("ADB 已配对但无法执行 shell")
                AdbBossManager.markPaired(connectPort)
                updateNotification("ADB 已配对，老板键可通过 shell 返回上一个应用")
            } catch (exc: Exception) {
                AdbBossManager.markError("ADB 配对失败：${exc.message ?: exc.javaClass.simpleName}")
                updateNotification("ADB 配对失败：${exc.message ?: exc.javaClass.simpleName}")
            } finally {
                AdbBossManager.setPairing(false)
                stopForegroundAndSelf()
            }
        }
    }

    private fun handlePairingCode(intent: Intent) {
        if (codeDeferred == null) {
            startPairing()
        }
        val code = intent.getStringExtra(EXTRA_PAIR_CODE)?.trim()
        if (code == null || !Regex("\\d{6}").matches(code)) {
            updateNotification("配对码必须是 6 位数字，请重新输入")
            return
        }
        val deferred = codeDeferred
        if (deferred == null || deferred.isCompleted) {
            updateNotification("配对会话已结束，请重新开始 ADB 配对")
            return
        }
        updateNotification("已收到配对码，正在配对…")
        deferred.complete(code)
    }

    private fun stopForegroundAndSelf() {
        try {
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        } catch (exc: Exception) {
            // Service is already stopping.
        }
        stopSelf()
    }

    private fun updateNotification(text: String) {
        try {
            getSystemService(NotificationManager::class.java)?.notify(NOTIFICATION_ID, buildNotification(text))
        } catch (exc: Exception) {
            // Notification delivery must not break pairing.
        }
    }

    private fun buildNotification(text: String): Notification {
        val contentIntent = Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        }
        val contentPendingIntent = PendingIntent.getActivity(
            this,
            0,
            contentIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_lock)
            .setContentTitle(getString(R.string.adb_pairing_title))
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(contentPendingIntent)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .build()
    }

    private fun createNotificationChannel() {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.adb_pairing_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = getString(R.string.adb_pairing_channel_description)
            setShowBadge(false)
        }
        manager.createNotificationChannel(channel)
    }

    companion object {
        private const val CHANNEL_ID = "phonelock_adb_pairing"
        private const val NOTIFICATION_ID = 1002
        private const val ACTION_START = "io.github.phonelock.android.action.ADB_PAIR_START"
        private const val ACTION_PAIR_CODE = "io.github.phonelock.android.action.ADB_PAIR_CODE"
        private const val ACTION_CANCEL = "io.github.phonelock.android.action.ADB_PAIR_CANCEL"
        private const val EXTRA_PAIR_CODE = "adb_pair_code_extra"

        fun start(context: Context) {
            val intent = Intent(context, AdbPairingService::class.java).setAction(ACTION_START)
            ContextCompat.startForegroundService(context, intent)
        }

        fun submitCode(context: Context, code: String) {
            val intent = Intent(context, AdbPairingService::class.java)
                .setAction(ACTION_PAIR_CODE)
                .putExtra(EXTRA_PAIR_CODE, code)
            ContextCompat.startForegroundService(context, intent)
        }

        fun cancel(context: Context) {
            val intent = Intent(context, AdbPairingService::class.java).setAction(ACTION_CANCEL)
            context.startService(intent)
        }
    }
}
