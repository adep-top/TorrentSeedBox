// tseed-bridge: Switch 端「应用级伴生」小工具
//
// 为什么需要它：纯 sysmodule 没有 applet 上下文，`pmshellLaunchProgram` 在真机上恒失败
// （nand 0x408 / sd 0xac47d802 / none 0xac000a08，sysmodule 和 applet 两种上下文都一样）。
// 但 `appletRequestLaunchApplication()` 在 LibraryApplet（相册 hbmenu 里跑的程序）上下文下
// 实测 rc=0x0 且游戏真的起来了 —— 所以「远程启动游戏」必须由本程序这类 applet 发起。
//
// 用法：从相册 hbmenu 打开本程序，保持在前台当「驾驶舱」。
//       Web 端发启动指令 → 写 sdmc:/switch/agent/queue.txt（每行一个 16 进制 TitleID）
//       → 本程序 0.5 s 内读到、把该行消费掉、请求系统启动该游戏。
//
// 说明：游戏一旦启动，本 applet 会被系统关闭（applet 与 application 互斥），
//       所以「游戏退出 → 桌面 → 再点一次本程序」是设计使然，不是 bug。
#include <switch.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <stdarg.h>

#define QUEUE_PATH "sdmc:/switch/agent/queue.txt"
#define LOG_PATH   "sdmc:/switch/bridge.log"
#define LAST_PATH  "sdmc:/switch/agent/last_launch.txt"  // 最近一次启动尝试的结果，Web 端直接展示
#define BEAT_PATH  "sdmc:/switch/agent/bridge.beat"  // 心跳：每 2 s 刷一次，Web 端据此判断「驾驶舱是否在前台」

static FILE* g_log = NULL;

static void logf_(const char* fmt, ...) {
    if (!g_log) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

// 取队列首行；成功返回 true 并写出 tid
static bool queuePeek(u64* tid, char* name, size_t nameLen) {
    FILE* f = fopen(QUEUE_PATH, "r");
    if (!f) return false;
    char line[256];
    bool got = false;
    while (fgets(line, sizeof line, f)) {
        char* p = line;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        if (!*p || *p == '#') continue;
        char* sp = strpbrk(p, " \t\r\n");
        if (sp) *sp = 0;
        *tid = strtoull(p, NULL, 16);
        if (name && nameLen) {
            name[0] = 0;
            if (sp) {
                char* q = sp + 1;
                while (*q == ' ' || *q == '\t') q++;
                size_t n = strcspn(q, "\r\n");
                if (n >= nameLen) n = nameLen - 1;
                memcpy(name, q, n);
                name[n] = 0;
            }
        }
        got = (*tid != 0);
        break;
    }
    fclose(f);
    return got;
}

// 消费掉队列首行（保留其余行）
static void queuePop(void) {
    FILE* f = fopen(QUEUE_PATH, "r");
    if (!f) return;
    char keep[8192];
    keep[0] = 0;
    size_t used = 0;
    char line[256];
    bool skipped = false;
    while (fgets(line, sizeof line, f)) {
        const char* p = line;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
        const bool blank = (*p == 0 || *p == '#');
        if (!skipped && !blank) {
            skipped = true;  // 丢掉第一条有效行
            continue;
        }
        const size_t n = strlen(line);
        if (used + n + 1 < sizeof keep) {
            memcpy(keep + used, line, n);
            used += n;
            keep[used] = 0;
        }
    }
    fclose(f);
    f = fopen(QUEUE_PATH, "w");
    if (f) {
        fputs(keep, f);
        fclose(f);
    }
}

int main(int argc, char** argv) {
    fsdevMountSdmc();
    g_log = fopen(LOG_PATH, "a");  // 追加：每次开 bridge 都留痕，不覆盖上一次的失败原因

    consoleInit(NULL);
    PadState pad;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);

    SetSysFirmwareVersion fw = {0};
    if (R_SUCCEEDED(setsysInitialize())) {
        setsysGetFirmwareVersion(&fw);
        setsysExit();
    }

    logf_("=== tseed-bridge start (appletType=%d) ===", (int)appletGetAppletType());
    logf_("firmware %d.%d.%d appletType=%d", fw.major, fw.minor, fw.micro, (int)appletGetAppletType());

    char lastName[128] = "-";
    char lastRc[64] = "-";
    u64  lastTid = 0;
    int  launched = 0;
    bool running = true;
    u64  tick = 0;

    while (running && appletMainLoop()) {
        padUpdate(&pad);
        const u64 down = padGetButtonsDown(&pad);
        if (down & HidNpadButton_Plus) running = false;

        u64 tid = 0;
        char name[128] = {0};
        if (queuePeek(&tid, name, sizeof name)) {
            queuePop();
            logf_("launch tid=%016llx name=%s", (unsigned long long)tid, name);
            const Result rc = appletRequestLaunchApplication(tid, NULL);
            snprintf(lastRc, sizeof lastRc, "0x%x", rc);
            lastTid = tid;
            snprintf(lastName, sizeof lastName, "%s", name[0] ? name : "-");
            FILE* lf = fopen(LAST_PATH, "w");
            if (lf) {
                fprintf(lf, "%016llx %s rc=0x%x %s\n", (unsigned long long)tid, name[0] ? name : "-", rc,
                        R_SUCCEEDED(rc) ? "ok" : "fail");
                fclose(lf);
            }
            if (R_SUCCEEDED(rc)) {
                launched++;
                logf_("  ok rc=0x%x, 系统应已把本 applet 换成游戏", rc);
            } else {
                // 失败就留在前台，把错误码显示出来，方便 Web 端和肉眼同时看到
                consoleClear();
                printf("\x1b[1;1H");
                printf("启动失败：%s\n\n", name[0] ? name : "-");
                printf("TitleID : %016llx\n", (unsigned long long)tid);
                printf("返回码  : 0x%x\n\n", rc);
                printf("可能原因：\n");
                printf("  1) 这款游戏需要更新包/本体完整（v0 + 大版本更新有时起不来）\n");
                printf("  2) 该游戏已经在前台运行\n");
                printf("  3) 系统用户/权限状态不满足\n\n");
                printf("按 + 退出；退出后重新打开可再试一次。\n");
                consoleUpdate(NULL);
                svcSleepThread(6000000000ULL);
                logf_("  failed rc=0x%x", rc);
            }
        }

        // 心跳：每 2 s 刷一次计数，Web 端看到数字在变就知道本程序还活着
        if ((tick % 4) == 0) {
            FILE* bf = fopen(BEAT_PATH, "w");
            if (bf) {
                fprintf(bf, "%llu %llu\n", (unsigned long long)tick, (unsigned long long)launched);
                fclose(bf);
            }
        }

        if ((tick++ % 30) == 0) {
            consoleClear();
            printf("\x1b[1;1H");
            printf("TSEED BRIDGE v1   (applet 伴生)\n\n");
            printf("固件      : %d.%d.%d\n", fw.major, fw.minor, fw.micro);
            printf("相册/队列 : %s\n", QUEUE_PATH);
            printf("已启动    : %d 次\n", launched);
            printf("最近      : %016llx  %s  rc=%s\n\n", (unsigned long long)lastTid, lastName, lastRc);
            printf("等待 Web 指令…（本页保持前台，按 + 退出）\n");
            consoleUpdate(NULL);
        }

        svcSleepThread(500000000ULL);  // 0.5 s
    }

    logf_("=== tseed-bridge exit ===");
    if (g_log) fclose(g_log);
    consoleExit(NULL);
    return 0;
}
