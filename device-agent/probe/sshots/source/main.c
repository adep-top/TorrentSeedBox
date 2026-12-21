// sshots: 截图探针（applet / LibraryApplet 上下文）
//
// D3 背景：sysmodule 上下文 SHOT 探针回传
//   applet_rc=0x00001159（libnx NotInitialized：applet service 会话在 sysmodule 未建立）
//   capssu_init=0x00066cce（caps:su 服务端拒绝该调用方）
// 本探针从 hbmenu 以 LibraryApplet 身份运行，逐条验证截图相关 API 在 applet 上下文能否打开/落盘：
//   1) appletSetScreenShotPermission(Enable)
//   2) appletSaveCurrentScreenshot()
//   3) capssuInitialize + capssuSaveScreenShot()（1280x720 RGBA 图案缓冲）
//   4) capsuInitialize（只读相册服务，仅探测能否在 applet 上下文打开）
// 结果同时写 sdmc:/switch/sshots.log 与 sdmc:/switch/agent/shot_probe.txt（KEY=rc=0x...），
// 由 sysmodule GET 命令读回平台。探针未真机验证前，结论不回填为 done。
#include <switch.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <stdlib.h>

static FILE* g_log = NULL;
static FILE* g_sum = NULL;

static void L(const char* fmt, ...) {
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (g_log) {
        fputs(buf, g_log);
        fputc('\n', g_log);
        fflush(g_log);
    }
}

// 记录一条返回码：日志 + 摘要文件（平台可读回）。
static void S(const char* key, Result rc) {
    char buf[160];
    snprintf(buf, sizeof buf, "%s=0x%08x", key, (unsigned)rc);
    L("%s", buf);
    if (g_sum) {
        fputs(buf, g_sum);
        fputc('\n', g_sum);
        fflush(g_sum);
    }
}

static void openLog(void) {
    g_log = fopen("sdmc:/switch/sshots.log", "w");
    g_sum = fopen("sdmc:/switch/agent/shot_probe.txt", "w");
    if (!g_sum) g_sum = fopen("sdmc:/switch/shot_probe.txt", "w");
}

int main(int argc, char** argv) {
    (void)argc;
    (void)argv;
    fsdevMountSdmc();
    openLog();

    L("=== sshots probe start ===");
    L("appletType=%d opMode=%d", (int)appletGetAppletType(), (int)appletGetOperationMode());

    // 1) 申请截图权限（applet 上下文应当已持有 applet 会话）
    Result rp = appletSetScreenShotPermission(AppletScreenShotPermission_Enable);
    S("perm", rp);

    // 2) applet 侧保存当前截图
    Result ra = appletSaveCurrentScreenshot(AlbumReportOption_Disable);
    S("applet_save", ra);

    // 3) caps:su 直接保存一张 1280x720 RGBA 图案（不依赖当前图层）
    Result ri = capssuInitialize();
    S("capssu_init", ri);
    if (R_SUCCEEDED(ri)) {
        const size_t sz = 0x384000; // 1280*720*4
        void* buf = malloc(sz);
        if (buf) {
            for (size_t i = 0; i < sz / 4; i++) {
                // 可辨识的对角渐变图案，便于相册里辨认探针产物
                ((u32*)buf)[i] = ((u32)(i & 0xff) << 24) | ((u32)((i >> 8) & 0xff) << 16) | 0xAAFFu;
            }
            CapsApplicationAlbumEntry entry = {};
            Result rb = capssuSaveScreenShot(buf, sz, AlbumReportOption_Disable, AlbumImageOrientation_Unknown0, &entry);
            S("capssu_save", rb);
            if (R_SUCCEEDED(rb)) {
                // v1 字段（7.0.0+）：size/hash/datetime/storage/content
                L("entry size=0x%llx hash=0x%llx storage=%u content=%u",
                  (unsigned long long)entry.v1.size, (unsigned long long)entry.v1.hash,
                  entry.v1.storage, entry.v1.content);
            }
            free(buf);
        } else {
            S("capssu_alloc", 1);
        }
        capssuExit();
    }

    // 4) caps:u（只读相册服务）能否在 applet 上下文打开
    Result ru = capsuInitialize();
    S("capsu_init", ru);
    if (R_SUCCEEDED(ru)) capsuExit();

    L("=== sshots probe end ===");
    if (g_log) fclose(g_log);
    if (g_sum) fclose(g_sum);
    return 0;
}
