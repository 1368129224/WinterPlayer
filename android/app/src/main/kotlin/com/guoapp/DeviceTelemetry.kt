package com.guoapp

import android.app.Activity
import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.MediaDrm
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.provider.Settings
import android.telephony.TelephonyManager
import android.util.DisplayMetrics
import android.view.WindowManager
import java.security.MessageDigest
import java.util.Locale
import java.util.TimeZone
import java.util.UUID
import kotlin.math.roundToInt

private val WIDEVINE_UUID = UUID.fromString("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed")

internal object DeviceTelemetry {
    fun collect(
        activity: Activity,
        isTv: Boolean,
    ): Map<String, Any?> {
        val context = activity.applicationContext
        val data = LinkedHashMap<String, Any?>()

        // A. 设备标识（无需权限）
        data["androidId"] =
            runCatching {
                Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID)
            }.getOrNull().orEmpty()
        data["widevineId"] = readWidevineId()

        // B. 硬件与机型信息
        data["manufacturer"] = Build.MANUFACTURER.orEmpty()
        data["brand"] = Build.BRAND.orEmpty()
        data["model"] = Build.MODEL.orEmpty()
        data["device"] = Build.DEVICE.orEmpty()
        data["product"] = Build.PRODUCT.orEmpty()
        data["hardware"] = Build.HARDWARE.orEmpty()
        data["board"] = Build.BOARD.orEmpty()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            data["socManufacturer"] = Build.SOC_MANUFACTURER.orEmpty()
            data["socModel"] = Build.SOC_MODEL.orEmpty()
        } else {
            data["socManufacturer"] = ""
            data["socModel"] = ""
        }
        data["supportedAbis"] = Build.SUPPORTED_ABIS?.toList() ?: emptyList<String>()
        data["cpuCores"] = Runtime.getRuntime().availableProcessors()

        val ram = readMemory(context)
        data["totalRamBytes"] = ram.first
        data["availRamBytes"] = ram.second

        val storage = readStorage()
        data["totalStorageBytes"] = storage.first
        data["availStorageBytes"] = storage.second

        val screen = readScreen(activity)
        data["screenWidthPx"] = screen.widthPx
        data["screenHeightPx"] = screen.heightPx
        data["densityDpi"] = screen.densityDpi
        data["refreshRateHz"] = screen.refreshRateHz

        data["isTv"] = isTv
        data["isEmulator"] = detectEmulator()

        // C. 系统与 App 环境
        data["osVersion"] = Build.VERSION.RELEASE.orEmpty()
        data["sdkInt"] = Build.VERSION.SDK_INT
        data["securityPatch"] = Build.VERSION.SECURITY_PATCH.orEmpty()
        data["buildDisplay"] = Build.DISPLAY.orEmpty()
        data["buildFingerprint"] = Build.FINGERPRINT.orEmpty()
        data["packageName"] = context.packageName
        data["installerPackage"] = readInstallerPackage(context)
        data["locale"] = Locale.getDefault().toLanguageTag()
        data["timezone"] = TimeZone.getDefault().id

        // D. 网络与状态
        data["networkType"] = readNetworkType(context)
        data["carrierName"] =
            runCatching {
                val tm = context.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager
                tm?.networkOperatorName
            }.getOrNull().orEmpty()

        val battery = readBattery(context)
        data["batteryLevel"] = battery.first
        data["isCharging"] = battery.second

        return data
    }

    private fun readWidevineId(): String {
        var drm: MediaDrm? = null
        return try {
            drm = MediaDrm(WIDEVINE_UUID)
            val raw = drm.getPropertyByteArray(MediaDrm.PROPERTY_DEVICE_UNIQUE_ID)
            if (raw.isEmpty()) {
                ""
            } else {
                val digest = MessageDigest.getInstance("SHA-256").digest(raw)
                digest.joinToString("") { "%02x".format(it) }
            }
        } catch (_: Throwable) {
            ""
        } finally {
            if (drm != null) {
                runCatching {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                        drm.close()
                    } else {
                        @Suppress("DEPRECATION")
                        drm.release()
                    }
                }
            }
        }
    }

    private fun readMemory(context: Context): Pair<Long, Long> {
        return runCatching {
            val am =
                context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
                    ?: return 0L to 0L
            val info = ActivityManager.MemoryInfo()
            am.getMemoryInfo(info)
            info.totalMem to info.availMem
        }.getOrDefault(0L to 0L)
    }

    private fun readStorage(): Pair<Long, Long> =
        runCatching {
            val stat = StatFs(Environment.getDataDirectory().path)
            stat.totalBytes to stat.availableBytes
        }.getOrDefault(0L to 0L)

    private data class ScreenInfo(
        val widthPx: Int,
        val heightPx: Int,
        val densityDpi: Int,
        val refreshRateHz: Int,
    )

    private fun readScreen(activity: Activity): ScreenInfo =
        runCatching {
            val dm = activity.resources.displayMetrics
            var width = dm.widthPixels
            var height = dm.heightPixels
            var refresh = 0
            val wm = activity.getSystemService(Context.WINDOW_SERVICE) as? WindowManager
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                wm?.maximumWindowMetrics?.bounds?.let { bounds ->
                    if (bounds.width() > 0 && bounds.height() > 0) {
                        width = bounds.width()
                        height = bounds.height()
                    }
                }
                refresh = activity.display?.refreshRate?.roundToInt() ?: 0
            } else {
                val real = DisplayMetrics()

                @Suppress("DEPRECATION")
                val display = wm?.defaultDisplay
                @Suppress("DEPRECATION")
                display?.getRealMetrics(real)
                if (real.widthPixels > 0 && real.heightPixels > 0) {
                    width = real.widthPixels
                    height = real.heightPixels
                }
                @Suppress("DEPRECATION")
                refresh = display?.refreshRate?.roundToInt() ?: 0
            }
            ScreenInfo(width, height, dm.densityDpi, refresh)
        }.getOrDefault(ScreenInfo(0, 0, 0, 0))

    private fun readInstallerPackage(context: Context): String =
        runCatching {
            val pm = context.packageManager
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                pm.getInstallSourceInfo(context.packageName).installingPackageName
            } else {
                @Suppress("DEPRECATION")
                pm.getInstallerPackageName(context.packageName)
            }
        }.getOrNull().orEmpty()

    private fun readNetworkType(context: Context): String {
        return runCatching {
            val cm =
                context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
                    ?: return "none"
            val network = cm.activeNetwork ?: return "none"
            val caps = cm.getNetworkCapabilities(network) ?: return "none"
            when {
                caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "vpn"
                caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
                caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
                caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
                else -> "other"
            }
        }.getOrDefault("none")
    }

    private fun readBattery(context: Context): Pair<Int, Boolean> {
        return runCatching {
            val intent =
                context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
                    ?: return -1 to false
            val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
            val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
            val pct = if (level >= 0 && scale > 0) level * 100 / scale else -1
            val status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
            val charging =
                status == BatteryManager.BATTERY_STATUS_CHARGING ||
                    status == BatteryManager.BATTERY_STATUS_FULL
            pct to charging
        }.getOrDefault(-1 to false)
    }

    private fun detectEmulator(): Boolean {
        val fp = Build.FINGERPRINT.lowercase(Locale.ROOT)
        val model = Build.MODEL.lowercase(Locale.ROOT)
        val hardware = Build.HARDWARE.lowercase(Locale.ROOT)
        val product = Build.PRODUCT.lowercase(Locale.ROOT)
        val brand = Build.BRAND.lowercase(Locale.ROOT)
        val device = Build.DEVICE.lowercase(Locale.ROOT)
        return fp.startsWith("generic") ||
            fp.startsWith("unknown") ||
            fp.contains("emulator") ||
            model.contains("google_sdk") ||
            model.contains("emulator") ||
            model.contains("android sdk built for x86") ||
            hardware.contains("goldfish") ||
            hardware.contains("ranchu") ||
            product.contains("sdk") ||
            product.contains("emulator") ||
            product.contains("simulator") ||
            product.contains("vbox86p") ||
            (brand.startsWith("generic") && device.startsWith("generic"))
    }
}
