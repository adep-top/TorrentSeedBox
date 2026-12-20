// =============================================================================
// TorrentShopNX 安装核心在“无 UI”环境下缺的那几个符号。
//
// 上游把这些定义放在 source/main.cpp 与 source/utils/switch_utils.cpp 里，
// 后者顺带把 borealis 也拉了进来。headless Agent 只补真正被用到的部分：
//   - g_appExiting / g_switch_service_mutex：上游在 main.cpp 定义
//   - util::backgroundBoostBegin/End：安装期间别让机器休眠、顺带提 CPU 频率
//   - util::getConsoleSdkVersion：判断 NCA 的 SDK 是否高于本机，用于兼容性提示
// =============================================================================

#include <switch.h>

#include <atomic>
#include <mutex>
#include <string>

#include "utils/log.h"
#include "utils/switch_utils.h"

std::atomic<bool> g_appExiting{false};
std::recursive_mutex g_switch_service_mutex;

namespace util {

static int g_boost_depth = 0;
static bool g_sleep_disabled = false;

void backgroundBoostBegin() {
    if (g_boost_depth++ > 0) return;
    // 安装期禁自动休眠，否则长任务会在中途黑屏被系统挂起
    if (!g_sleep_disabled) {
        Result rc = appletSetAutoSleepDisabled(true);
        if (R_SUCCEEDED(rc)) {
            g_sleep_disabled = true;
            logLine("stubs: auto-sleep disabled for install");
        } else {
            logLine("stubs: appletSetAutoSleepDisabled(true) failed rc=" + std::to_string(rc));
        }
    }
}

void backgroundBoostEnd() {
    if (g_boost_depth == 0) return;
    if (--g_boost_depth > 0) return;
    if (g_sleep_disabled) {
        appletSetAutoSleepDisabled(false);
        g_sleep_disabled = false;
        logLine("stubs: auto-sleep restored");
    }
}

SdkVersion getConsoleSdkVersion() {
    static SdkVersion cached;
    static bool cached_done = false;
    if (cached_done) return cached;

    Result rc = setsysInitialize();
    if (R_SUCCEEDED(rc)) {
        SetSysFirmwareVersion fw = {};
        if (R_SUCCEEDED(setsysGetFirmwareVersion(&fw))) {
            cached.major = fw.major;
            cached.minor = fw.minor;
            cached.micro = fw.micro;
            cached.valid = true;
            logLine("stubs: console firmware " + cached.toString() + " (" +
                    std::string(fw.display_version) + ")");
        }
        setsysExit();
    }
    if (!cached.valid) {
        u32 hos = hosversionGet();
        if (hos > 0) {
            cached.major = HOSVER_MAJOR(hos);
            cached.minor = HOSVER_MINOR(hos);
            cached.micro = HOSVER_MICRO(hos);
            cached.valid = true;
            logLine("stubs: console SDK from hosversion " + cached.toString());
        }
    }

    cached_done = true;
    return cached;
}

} // namespace util
