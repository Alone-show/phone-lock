package io.github.phonelock.android.admin

import android.app.admin.DeviceAdminReceiver

/** Receiver declared with only the force-lock policy and BIND_DEVICE_ADMIN permission. */
class LockDeviceAdminReceiver : DeviceAdminReceiver()
