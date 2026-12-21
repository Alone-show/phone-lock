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
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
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
import io.github.phonelock.android.admin.LockDeviceAdminReceiver
import io.github.phonelock.android.controller.AppController
import io.github.phonelock.android.controller.PairingPromptManager
import io.github.phonelock.android.core.PairDirection
import io.github.phonelock.android.core.DiscoveredPeer
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.data.PairedPeer
import io.github.phonelock.android.net.localIpv4Addresses
import io.github.phonelock.android.service.LockAccessibility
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
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) refreshKey++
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

    val accessibility by produceState(initialValue = LockAccessibility.state(context)) {
        while (true) {
            value = LockAccessibility.state(context)
            delay(2_000)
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
        openSettings(context, Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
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
                    onToggle = onCompatibilityToggle,
                    onOpenSettings = onAccessibilityFix,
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
    onToggle: (Boolean) -> Unit,
    onOpenSettings: () -> Unit,
) {
    SectionCard(title = "兼容") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = when {
                        accessibility.enabled && accessibility.connected -> "无障碍已连接"
                        accessibility.enabled -> "无障碍等待连接"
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
        OutlinedButton(
            onClick = onOpenSettings,
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
        ) {
            Text("无障碍设置")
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

private fun openSettings(context: Context, intent: Intent) {
    try {
        context.startActivity(intent)
    } catch (exc: Exception) {
        toast(context, "无法打开系统设置")
    }
}

private fun toast(context: Context, text: String) {
    Toast.makeText(context, text, Toast.LENGTH_SHORT).show()
}
