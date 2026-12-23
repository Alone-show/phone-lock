package io.github.phonelock.android.ui

import android.Manifest
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.provider.Settings
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.phonelock.android.R
import io.github.phonelock.android.adb.AdbBossManager
import io.github.phonelock.android.adb.AdbPairingService
import io.github.phonelock.android.admin.LockDeviceAdminReceiver
import io.github.phonelock.android.controller.AppController
import io.github.phonelock.android.controller.PairingPromptManager
import io.github.phonelock.android.core.PairDirection
import io.github.phonelock.android.core.DiscoveredPeer
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.data.PairedPeer
import io.github.phonelock.android.net.localIpv4Addresses
import io.github.phonelock.android.service.LockAccessibility
import io.github.phonelock.android.service.LockAccessibilityService
import io.github.phonelock.android.service.LockForegroundService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

private val AppColorScheme = lightColorScheme(
    primary = Color(0xFF1F4B99),
    onPrimary = Color.White,
    primaryContainer = Color(0xFFDCE6FF),
    onPrimaryContainer = Color(0xFF0A1F44),
    secondary = Color(0xFF4F5B71),
    background = Color(0xFFF6F7FB),
    onBackground = Color(0xFF171C24),
    surface = Color(0xFFFFFFFF),
    onSurface = Color(0xFF171C24),
    surfaceVariant = Color(0xFFE9EDF5),
    onSurfaceVariant = Color(0xFF4A5567),
    outline = Color(0xFF8B95A7),
    error = Color(0xFFB3261E),
)

@Composable
fun PhoneLockTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = AppColorScheme, content = content)
}

@Composable
fun PhoneLockScreen(controller: AppController) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var refreshKey by remember { mutableStateOf(0) }
    val checklist = remember(refreshKey) { Checklist.read(context) }
    val snackbarHostState = remember { SnackbarHostState() }

    DisposableEffect(lifecycleOwner) {
        LockAccessibility.refresh(context)
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                refreshKey++
                LockAccessibility.refresh(context)
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    val prompt by controller.prompt.collectAsStateWithLifecycle()
    val paired by controller.paired.collectAsStateWithLifecycle()
    val nearby by controller.nearby.collectAsStateWithLifecycle()
    val running by controller.serviceRunning.collectAsStateWithLifecycle()
    val message by controller.message.collectAsStateWithLifecycle()
    val compatibilityMode by controller.fingerprintMode.collectAsStateWithLifecycle()

    val accessibility by LockAccessibility.state.collectAsStateWithLifecycle()
    val adbState by AdbBossManager.state.collectAsStateWithLifecycle()
    var showAdbPairDialog by rememberSaveable { mutableStateOf(false) }
    var adbPairingCode by rememberSaveable { mutableStateOf("") }
    var accessibilityWaitExpired by remember { mutableStateOf(false) }
    var accessibilityCheckTick by remember { mutableStateOf(0) }

    LaunchedEffect(accessibility.enabled, accessibility.connected, accessibilityCheckTick) {
        accessibilityWaitExpired = false
        if (accessibility.enabled && !accessibility.connected) {
            var attempts = 0
            while (attempts < 20 && !LockAccessibility.state.value.connected) {
                delay(500)
                LockAccessibility.refresh(context)
                attempts++
            }
            accessibilityWaitExpired = !LockAccessibility.state.value.connected
        }
    }

    val localIps by produceState(initialValue = emptyList<String>()) {
        while (true) {
            value = withContext(Dispatchers.IO) { localIpv4Addresses() }
            delay(3_000)
        }
    }

    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { refreshKey++ }

    val adminIntent = remember(context) {
        Intent(DevicePolicyManager.ACTION_ADD_DEVICE_ADMIN)
            .putExtra(
                DevicePolicyManager.EXTRA_DEVICE_ADMIN,
                ComponentName(context, LockDeviceAdminReceiver::class.java),
            )
            .putExtra(
                DevicePolicyManager.EXTRA_ADD_EXPLANATION,
                context.getString(R.string.device_admin_description),
            )
    }
    val adminLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { refreshKey++ }

    LaunchedEffect(message?.id) {
        val current = message ?: return@LaunchedEffect
        snackbarHostState.showSnackbar(
            message = current.text,
            withDismissAction = true,
            duration = if (current.isError) SnackbarDuration.Long else SnackbarDuration.Short,
        )
        controller.consumeMessage(current.id)
    }

    val onToggleService: (Boolean) -> Unit = { enable ->
        if (enable) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
                PackageManager.PERMISSION_GRANTED
            ) {
                notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
            controller.setServiceDesired(true)
            try {
                ContextCompat.startForegroundService(
                    context,
                    Intent(context, LockForegroundService::class.java),
                )
            } catch (exc: Exception) {
                controller.setServiceDesired(false)
                controller.reportServiceFailure("无法启动锁屏服务，请稍后重试")
            }
        } else {
            controller.setServiceDesired(false)
            context.stopService(Intent(context, LockForegroundService::class.java))
        }
    }

    val onNotificationFix: () -> Unit = {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            openSettings(
                context,
                Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName),
            )
        }
    }
    val onAdminFix: () -> Unit = {
        try {
            adminLauncher.launch(adminIntent)
        } catch (exc: Exception) {
            toast(context, "无法打开设备管理员设置")
        }
    }
    val onSecureFix: () -> Unit = {
        openSettings(context, Intent(Settings.ACTION_SECURITY_SETTINGS))
    }
    val onBatteryFix: () -> Unit = {
        openSettings(context, Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
    }
    val onAccessibilityFix: () -> Unit = {
        openAccessibilitySettings(context)
    }
    val onAccessibilityRefresh: () -> Unit = {
        accessibilityCheckTick++
        LockAccessibility.refresh(context)
    }
    val onAdbPair: () -> Unit = {
        AdbPairingService.start(context)
        adbPairingCode = ""
        showAdbPairDialog = true
    }
    val onCommandsToggle: (Boolean) -> Unit = { enabled ->
        AdbBossManager.setCommandsEnabled(enabled)
    }
    val onCompatibilityToggle: (Boolean) -> Unit = { enable ->
        controller.setFingerprintMode(enable)
        if (enable && !accessibility.enabled) {
            onAccessibilityFix()
        }
    }

    val computers = nearby.filter { it.kind == Protocol.KIND_PC }
    val onlinePcIds = computers.map { it.deviceId }.toSet()
    val onlinePairedCount = paired.count { it.deviceId in onlinePcIds }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = MaterialTheme.colorScheme.background,
        snackbarHost = { SnackbarHost(snackbarHostState) },
    ) { innerPadding ->
        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            item { Header() }
            item {
                ServiceCard(
                    running = running,
                    localIps = localIps,
                    pairedCount = paired.size,
                    onlinePairedCount = onlinePairedCount,
                    onToggle = onToggleService,
                )
            }
            item {
                CompatibilityCard(
                    enabled = compatibilityMode,
                    accessibility = accessibility,
                    waitExpired = accessibilityWaitExpired,
                    onToggle = onCompatibilityToggle,
                    onOpenSettings = onAccessibilityFix,
                    onRefresh = onAccessibilityRefresh,
                )
            }
            item {
                AdbBossCard(
                    state = adbState,
                    onPair = onAdbPair,
                    onCommandsToggle = onCommandsToggle,
                )
            }
            if (!checklist.allDone) {
                item {
                    ChecklistCard(
                        checklist = checklist,
                        onNotificationFix = onNotificationFix,
                        onAdminFix = onAdminFix,
                        onSecureFix = onSecureFix,
                        onBatteryFix = onBatteryFix,
                    )
                }
            }
            item {
                NearbyCard(
                    computers = computers,
                    running = running,
                    pairingActive = prompt != null,
                    onPair = { controller.initiatePairing(it) },
                )
            }
            item {
                PairedCard(
                    paired = paired,
                    onlinePcs = computers,
                    onUnpair = { controller.unpair(it) },
                )
            }
        }
    }

    prompt?.let { active ->
        PairingDialog(
            prompt = active,
            onConfirm = { controller.resolvePairingPrompt(active.id, true) },
            onDecline = { controller.resolvePairingPrompt(active.id, false) },
        )
    }

    if (showAdbPairDialog) {
        AdbPairingDialog(
            state = adbState,
            code = adbPairingCode,
            onCodeChange = { value ->
                adbPairingCode = value.filter(Char::isDigit).take(6)
            },
            onOpenWirelessDebugging = { openWirelessDebugging(context) },
            onSubmit = { AdbPairingService.submitCode(context, adbPairingCode) },
            onDismiss = {
                AdbPairingService.cancel(context)
                showAdbPairDialog = false
            },
        )
    }
}

@Composable
private fun AdbPairingDialog(
    state: AdbBossManager.State,
    code: String,
    onCodeChange: (String) -> Unit,
    onOpenWirelessDebugging: () -> Unit,
    onSubmit: () -> Unit,
    onDismiss: () -> Unit,
) {
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Surface(
            shape = RoundedCornerShape(18.dp),
            color = MaterialTheme.colorScheme.surface,
            tonalElevation = 6.dp,
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 10.dp),
        ) {
            Column(
                modifier = Modifier.padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = "ADB 配对",
                    style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.Bold,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = "保持系统配对弹窗打开，输入 6 位码",
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(
                        onClick = onOpenWirelessDebugging,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                    ) {
                        Text("打开无线调试")
                    }
                }
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = MaterialTheme.colorScheme.surfaceVariant,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        text = code.padEnd(6, '·'),
                        modifier = Modifier.padding(vertical = 4.dp),
                        textAlign = TextAlign.Center,
                        style = MaterialTheme.typography.titleLarge,
                        fontFamily = FontFamily.Monospace,
                        letterSpacing = 6.sp,
                    )
                }
                AdbPairingKeypad(code = code, onCodeChange = onCodeChange)
                if (state.message.isNotBlank()) {
                    Text(
                        text = state.message,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else if (state.pairing) {
                    Text(
                        text = "正在等待配对码…",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else if (state.paired) {
                    Text(
                        text = "ADB 已配对成功，可以关闭此窗口。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End,
                ) {
                    TextButton(onClick = onDismiss) {
                        Text("取消")
                    }
                    TextButton(
                        onClick = onSubmit,
                        enabled = code.length == 6,
                    ) {
                        Text("配对")
                    }
                }
            }
        }
    }
}

@Composable
private fun AdbPairingKeypad(
    code: String,
    onCodeChange: (String) -> Unit,
) {
    val rows = listOf(
        listOf("1", "2", "3", "4", "5", "6"),
        listOf("7", "8", "9", "0", "删除", "清空"),
    )
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        rows.forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                row.forEach { label ->
                    OutlinedButton(
                        onClick = {
                            when (label) {
                                "清空" -> onCodeChange("")
                                "删除" -> onCodeChange(code.dropLast(1))
                                else -> if (code.length < 6) onCodeChange(code + label)
                            }
                        },
                        modifier = Modifier
                            .weight(1f)
                            .height(30.dp),
                        contentPadding = PaddingValues(0.dp),
                    ) {
                        Text(
                            text = label,
                            style = MaterialTheme.typography.bodyMedium,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun Header() {
    Column(modifier = Modifier.padding(top = 2.dp)) {
        Text(
            text = "快捷锁屏",
            style = MaterialTheme.typography.headlineMedium,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.primary,
        )
    }
}

@Composable
private fun SectionCard(
    title: String,
    subtitle: String? = null,
    content: @Composable () -> Unit,
) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = Color.White),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = title,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            if (subtitle != null) {
                Text(
                    text = subtitle,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            content()
        }
    }
}

@Composable
private fun ServiceCard(
    running: Boolean,
    localIps: List<String>,
    pairedCount: Int,
    onlinePairedCount: Int,
    onToggle: (Boolean) -> Unit,
) {
    SectionCard(title = "锁屏服务") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = if (running) "服务运行中" else "服务未开启",
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium,
                    color = if (running) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Switch(checked = running, onCheckedChange = onToggle)
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.surfaceVariant)
        Text(
            text = "IP：${if (localIps.isEmpty()) "未连接 Wi-Fi" else localIps.joinToString("、")}",
            style = MaterialTheme.typography.bodyMedium,
        )
        Text(
            text = when {
                !running -> "已配对电脑：服务未开启"
                pairedCount == 0 -> "已配对电脑：无"
                else -> "已配对电脑：$onlinePairedCount / $pairedCount 台在线"
            },
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = if (running && onlinePairedCount > 0) FontWeight.Medium else FontWeight.Normal,
            color = if (running && onlinePairedCount > 0) {
                MaterialTheme.colorScheme.primary
            } else {
                MaterialTheme.colorScheme.onSurfaceVariant
            },
        )
    }
}

@Composable
private fun CompatibilityCard(
    enabled: Boolean,
    accessibility: LockAccessibility.State,
    waitExpired: Boolean,
    onToggle: (Boolean) -> Unit,
    onOpenSettings: () -> Unit,
    onRefresh: () -> Unit,
) {
    SectionCard(title = "兼容") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = when {
                        accessibility.enabled && accessibility.connected -> "无障碍已连接"
                        accessibility.enabled && waitExpired -> "无障碍已开启，但尚未连接"
                        accessibility.enabled -> "已开启，等待系统连接…"
                        else -> "无障碍未开启"
                    },
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium,
                    color = if (accessibility.connected) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.onSurfaceVariant
                    },
                )
            }
            Switch(checked = enabled, onCheckedChange = onToggle)
        }
        if (accessibility.enabled && waitExpired) {
            Text(
                text = "请检查系统无障碍开关，然后点“重新检测”。",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            OutlinedButton(
                onClick = onOpenSettings,
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
            ) {
                Text("无障碍设置")
            }
            if (accessibility.enabled && !accessibility.connected) {
                TextButton(onClick = onRefresh) {
                    Text("重新检测")
                }
            }
        }
    }
}

@Composable
private fun AdbBossCard(
    state: AdbBossManager.State,
    onPair: () -> Unit,
    onCommandsToggle: (Boolean) -> Unit,
) {
    SectionCard(title = "ADB 返回") {
        Text(
            text = when {
                Build.VERSION.SDK_INT < Build.VERSION_CODES.R -> "需要 Android 11 或更高版本"
                state.pairing -> "正在配对…"
                state.paired -> "ADB 已配对（老板键优先走 shell）"
                else -> "未配对（使用最近任务回退）"
            },
            style = MaterialTheme.typography.bodyMedium,
            color = if (state.paired) {
                MaterialTheme.colorScheme.primary
            } else {
                MaterialTheme.colorScheme.onSurfaceVariant
            },
        )
        if (state.message.isNotBlank()) {
            Text(
                text = state.message,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(
            text = "需要开启无线调试；让系统配对弹窗保持打开，在 App 弹窗用数字键输入 6 位配对码。",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        OutlinedButton(
            onClick = onPair,
            enabled = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && !state.pairing,
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
        ) {
            Text(if (state.paired) "重新配对" else "ADB 配对")
        }
        Row(
            modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "允许电脑执行自定义脚本",
                    style = MaterialTheme.typography.bodyMedium,
                )
                Text(
                    text = "脚本以 ADB shell 权限在高权限环境下执行；只应为可信的已配对电脑开启。默认关闭。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Switch(
                checked = state.commandsEnabled,
                onCheckedChange = onCommandsToggle,
            )
        }
    }
}

@Composable
private fun ChecklistCard(
    checklist: ChecklistState,
    onNotificationFix: () -> Unit,
    onAdminFix: () -> Unit,
    onSecureFix: () -> Unit,
    onBatteryFix: () -> Unit,
) {
    SectionCard(title = "设置检查") {
        ChecklistRow(
            title = "通知权限",
            done = checklist.notificationsReady,
            actionLabel = "允许",
            onAction = onNotificationFix,
        )
        HorizontalDivider(color = MaterialTheme.colorScheme.surfaceVariant)
        ChecklistRow(
            title = "设备管理员",
            done = checklist.adminActive,
            actionLabel = "开启",
            onAction = onAdminFix,
        )
        HorizontalDivider(color = MaterialTheme.colorScheme.surfaceVariant)
        ChecklistRow(
            title = "安全锁屏",
            done = checklist.deviceSecure,
            actionLabel = "去设置",
            onAction = onSecureFix,
        )
        HorizontalDivider(color = MaterialTheme.colorScheme.surfaceVariant)
        ChecklistRow(
            title = "电池优化白名单",
            done = checklist.batteryUnrestricted,
            actionLabel = "去设置",
            onAction = onBatteryFix,
        )
    }
}

@Composable
private fun ChecklistRow(
    title: String,
    done: Boolean,
    actionLabel: String,
    onAction: () -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = title,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
            )
        }
        if (done) {
            Text(
                text = "已完成",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier.padding(start = 12.dp),
            )
        } else {
            OutlinedButton(
                onClick = onAction,
                modifier = Modifier.padding(start = 12.dp),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
            ) {
                Text(actionLabel)
            }
        }
    }
}

@Composable
private fun NearbyCard(
    computers: List<DiscoveredPeer>,
    running: Boolean,
    pairingActive: Boolean,
    onPair: (DiscoveredPeer) -> Unit,
) {
    SectionCard(title = "附近电脑") {
        if (computers.isEmpty()) {
            Text(
                text = if (running) {
                    "正在搜索电脑…"
                } else {
                    "服务开启后显示附近电脑"
                },
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            computers.forEachIndexed { index, peer ->
                if (index > 0) {
                    HorizontalDivider(color = MaterialTheme.colorScheme.surfaceVariant)
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = peer.name,
                            style = MaterialTheme.typography.bodyLarge,
                            fontWeight = FontWeight.Medium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            text = "${peer.host}:${peer.port}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    OutlinedButton(
                        onClick = { onPair(peer) },
                        enabled = running && !pairingActive,
                        modifier = Modifier.padding(start = 12.dp),
                        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
                    ) {
                        Text("配对")
                    }
                }
            }
        }
    }
}

@Composable
private fun PairedCard(
    paired: List<PairedPeer>,
    onlinePcs: List<DiscoveredPeer>,
    onUnpair: (PairedPeer) -> Unit,
) {
    SectionCard(title = "已配对电脑") {
        if (paired.isEmpty()) {
            Text(
                text = "还没有已配对的电脑。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            paired.forEachIndexed { index, peer ->
                if (index > 0) {
                    HorizontalDivider(color = MaterialTheme.colorScheme.surfaceVariant)
                }
                val onlinePeer = onlinePcs.firstOrNull { it.deviceId == peer.deviceId }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = peer.name,
                            style = MaterialTheme.typography.bodyLarge,
                            fontWeight = FontWeight.Medium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            text = if (onlinePeer != null) {
                                "● 在线 · ${onlinePeer.host}"
                            } else {
                                "○ 离线"
                            },
                            style = MaterialTheme.typography.bodySmall,
                            fontWeight = if (onlinePeer != null) FontWeight.Medium else FontWeight.Normal,
                            color = if (onlinePeer != null) {
                                MaterialTheme.colorScheme.primary
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    TextButton(
                        onClick = { onUnpair(peer) },
                        modifier = Modifier.padding(start = 8.dp),
                    ) {
                        Text("解除配对")
                    }
                }
            }
        }
    }
}

@Composable
private fun PairingDialog(
    prompt: PairingPromptManager.Prompt,
    onConfirm: () -> Unit,
    onDecline: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDecline,
        title = {
            Text(
                text = if (prompt.direction == PairDirection.INCOMING) "电脑请求配对" else "确认与电脑配对",
            )
        },
        text = {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(
                    text = "“${prompt.peerName}”",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    textAlign = TextAlign.Center,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = if (prompt.direction == PairDirection.INCOMING) {
                        "请求与这台手机配对"
                    } else {
                        "即将与此电脑配对"
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Surface(
                    color = MaterialTheme.colorScheme.primaryContainer,
                    shape = RoundedCornerShape(14.dp),
                ) {
                    Text(
                        text = prompt.sas,
                        style = MaterialTheme.typography.displaySmall,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 6.sp,
                        color = MaterialTheme.colorScheme.onPrimaryContainer,
                        modifier = Modifier.padding(horizontal = 22.dp, vertical = 12.dp),
                    )
                }
            }
        },
        confirmButton = {
            Button(onClick = onConfirm) { Text("确认配对") }
        },
        dismissButton = {
            TextButton(onClick = onDecline) { Text("拒绝") }
        },
    )
}

private fun openAccessibilitySettings(context: Context) {
    if (Build.MANUFACTURER.equals("vivo", ignoreCase = true)) {
        val component = ComponentName(context, LockAccessibilityService::class.java)
        val direct = Intent()
            .setComponent(
                ComponentName(
                    "com.android.settings",
                    "com.vivo.settings.VivoSubSettings",
                ),
            )
            .putExtra(
                ":settings:show_fragment",
                "com.android.settings.accessibility.AccessibilityDetailsSettingsFragment",
            )
            .putExtra(":settings:show_fragment_title", "快捷锁屏")
            .putExtra(Intent.EXTRA_COMPONENT_NAME, component.flattenToString())
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            context.startActivity(direct)
            return
        } catch (exc: Exception) {
            // Fall through to the public accessibility list.
        }
    }
    openSettings(context, Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
}

private fun openSettings(context: Context, intent: Intent) {
    try {
        context.startActivity(intent)
    } catch (exc: Exception) {
        toast(context, "无法打开系统设置")
    }
}

private fun openWirelessDebugging(context: Context) {
    if (Build.MANUFACTURER.equals("vivo", ignoreCase = true)) {
        val direct = Intent()
            .setComponent(
                ComponentName(
                    "com.android.settings",
                    "com.vivo.settings.VivoSubSettings",
                ),
            )
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_LAUNCH_ADJACENT)
            .putExtra(
                ":settings:show_fragment",
                "com.android.settings.development.AdbWirelessDebuggingFragment",
            )
            .putExtra(":settings:show_fragment_title", "无线调试")
        try {
            context.startActivity(direct)
            return
        } catch (exc: Exception) {
            // Fall through to the public Developer options screen.
        }
    }
    openSettings(
        context,
        Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_LAUNCH_ADJACENT),
    )
}

private fun toast(context: Context, text: String) {
    Toast.makeText(context, text, Toast.LENGTH_SHORT).show()
}
