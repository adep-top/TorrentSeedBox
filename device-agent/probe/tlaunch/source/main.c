// tlaunch: 探针 —— 从 applet / application 上下文验证「启动游戏」与「截图」两条 API 是否可用。
// 结果写到 sdmc:/switch/tlaunch.log，由 sysmodule 的 GET 命令读回。
#include <switch.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>

static FILE* g = NULL;
static void L(const char* fmt, ...) {
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (g) {
        fputs(buf, g);
        fputc('\n', g);
        fflush(g);
    }
}

static const u64 GAME_BOXING = 0x0100B410138C0000ULL;  // 拳击特工
static const u64 GAME_SUIKA = 0x0100D3D02477A000ULL;   // Suika

static void openLog(void) {
    static const char* paths[] = {"sdmc:/switch/tlaunch.log", "sdmc:/tlaunch.log", "sdmc:/tseed/tlaunch.log"};
    for (unsigned i = 0; i < sizeof paths / sizeof *paths; i++) {
        g = fopen(paths[i], "w");
        if (g) {
            L("tlaunch log at %s", paths[i]);
            return;
        }
    }
}

int main(int argc, char** argv) {
    fsdevMountSdmc();
    openLog();
    L("=== tlaunch probe start ===");

    SetSysFirmwareVersion fw = {0};
    if (R_SUCCEEDED(setsysInitialize())) {
        if (R_SUCCEEDED(setsysGetFirmwareVersion(&fw))) L("firmware %d.%d.%d", fw.major, fw.minor, fw.micro);
        setsysExit();
    }
    L("appletType=%d", (int)appletGetAppletType());
    L("opMode=%d", (int)appletGetOperationMode());

    // 1) 截图（applet 上下文应当可用；sysmodule 里曾回 0x1159）
    Result rc = appletSaveCurrentScreenshot(AlbumReportOption_Disable);
    L("appletSaveCurrentScreenshot rc=0x%x", rc);

    // 2) pm:shell 启动（sysmodule 里恒失败，看有没有上下文差异）
    if (R_SUCCEEDED(pmshellInitialize())) {
        const NcmStorageId ids[] = {NcmStorageId_None, NcmStorageId_BuiltInUser, NcmStorageId_SdCard};
        const char* names[] = {"none", "nand-user", "sd"};
        for (int i = 0; i < 3; i++) {
            NcmProgramLocation loc = {GAME_BOXING, ids[i]};
            u64 pid = 0;
            Result r = pmshellLaunchProgram(0, &loc, &pid);
            L("pmshellLaunchProgram(%s) rc=0x%x pid=%llu", names[i], r, (unsigned long long)pid);
            if (R_SUCCEEDED(r) && pid) svcSleepThread(2500000000ULL);
        }
        Result rt = pmshellTerminateProgram(GAME_BOXING);
        L("pmshellTerminateProgram rc=0x%x", rt);
        pmshellExit();
    } else {
        L("pmshellInitialize failed");
    }

    // 3) applet 请求启动应用（LibraryApplet 在 5.0.0+ 允许；application_id=0 表示重启自己）
    rc = appletRequestLaunchApplication(GAME_BOXING, NULL);
    L("appletRequestLaunchApplication(boxing) rc=0x%x", rc);
    if (R_FAILED(rc)) {
        rc = appletRequestLaunchApplication(GAME_SUIKA, NULL);
        L("appletRequestLaunchApplication(suika) rc=0x%x", rc);
    }

    L("=== tlaunch probe end ===");
    if (g) fclose(g);
    return 0;
}
