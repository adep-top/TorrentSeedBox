// tseed-sys v14 —— 常驻底座 + 静态栈线程 + 接受线程保活 + 远程读写
#include <switch.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <netdb.h>
#include <stdlib.h>
#include <stdint.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>
#include <curl/curl.h>
#include <mbedtls/sha256.h>

#define HEAP_SIZE (4 * 1024 * 1024)
#define QSIZE (48 * 1024)
#define TCP_PORT 8099
#define STACK_WRITER 0x8000
#define STACK_TCP 0x8000
#define STACK_WORKER 0x20000
#define STACK_POLL 0x10000
#define QDEPTH 4

u32 __nx_applet_type = AppletType_None;
u32 __nx_fs_num_sessions = 8;

void __libnx_initheap(void) {
    static u8 inner_heap[HEAP_SIZE];
    extern void* fake_heap_start;
    extern void* fake_heap_end;
    fake_heap_start = inner_heap; fake_heap_end = inner_heap + sizeof(inner_heap);
}

static u8 g_stack_writer[STACK_WRITER] __attribute__((aligned(0x1000)));
static u8 g_stack_tcp[STACK_TCP] __attribute__((aligned(0x1000)));
static u8 g_stack_worker[STACK_WORKER] __attribute__((aligned(0x1000)));
static u8 g_stack_poll[STACK_POLL] __attribute__((aligned(0x1000)));
static u8 g_stack_tasks[STACK_POLL] __attribute__((aligned(0x1000)));
static u8 g_stack_tr[STACK_WORKER] __attribute__((aligned(0x1000)));

static const u16 PEER_PORT = 9999;
static const char* LOG_PATH = "/switch/agent/sys25.log";
static void logf_(const char* fmt, ...);

static int  g_sock = -1;
static struct sockaddr_in g_peer;
static char g_peer_ip[64] = "192.168.2.1";
static bool g_send_ok = false;
static u32  g_reopen = 0, g_sent = 0, g_tcp_conns = 0, g_lines = 0, g_worker_ok = 0;
static char g_q[QSIZE]; static size_t g_ql = 0;
static Mutex g_mtx, g_qmtx;

static char g_wq[24 * 1024]; static size_t g_wql = 0;
static Result g_wrc = 0; static bool g_w_sd = false, g_w_ok = false;
static char g_lastcmd[96] = "-";
static u64 g_t0 = 0;
static int g_udperr = 0;
static volatile u64 g_dl_done = 0, g_dl_total = 0; static volatile int g_dl_state = 0;
/* 平台远程接入（remote.conf 出站心跳） */
static volatile u32 g_hb_ok = 0, g_hb_err = 0, g_hb_code = 0;
/* v34：平台任务拉取/执行/回写 */
static volatile u32 g_task_polls = 0, g_task_ok = 0, g_task_err = 0, g_task_rep = 0;
static volatile int g_task_busy = 0;
static char g_task_last[64] = "-";
/* v47：任务回包缓冲由 16 KiB 扩到 64 KiB。真机全量 APP LIST 698 条 ≈ 26.8 KiB，
 * 旧 16 KiB 与下游 8192 B 捕获缓冲都会在枚举中途截断；64 KiB 留有约 2.4× 余量。
 * 缓冲为静态全局 BSS，不在 poll/worker 线程栈上放大数组。 */
#define TASK_RESP_CAP (64 * 1024)
static char g_task_resp[TASK_RESP_CAP];
static int g_rep_pending_id = 0;
static int g_rep_pending_ok = 0;
/* v49（L1）：真实「拾取」锚点。任务拉取真正取走（解析到 command）时抓 epoch 秒，
 * 随回包带 picked_at；poll_gap=上次取任务回包→本次取走任务的秒数，用于验证空闲退避。
 * 旧平台不认这两个字段（payload.get 缺省 None），保持向后兼容；取不到时间则不带字段，
 * 平台侧回退 updated_at 代理锚点。 */
static volatile s64 g_task_picked_at = -1;   /* 本次回包携带的真实拾取时刻 */
static volatile s64 g_task_poll_gap = -1;    /* 上次回包→本次拾取秒数，-1 表示未知 */
static s64 g_task_prev_fetch_at = -1;        /* 上一次任务拉取结束的 epoch 秒 */
/* v37：平台文件传输（upload=设备→平台，download=平台→设备） */
static volatile u32 g_tr_ok = 0, g_tr_err = 0;
static volatile int g_tr_busy = 0;
/* v38：TLS 证书校验 + 空闲轮询退避；v39：传输文件下载补设备鉴权头 X-Device-Token。
 * v48（docs/17 §H H1）：任务通道与心跳解耦——心跳仍走 poll_interval_s（默认 15s，省电）；
 * 任务通道改走服务端长轮询（?wait=18s，服务端有任务立即返回、无任务挂起到超时），空闲退避
 * 收紧到 base 2s / cap 10s；任务执行回包后立即连拉，不叠加上一轮空闲睡眠。 */
/* v49（L1，docs/17 §L）：真实拾取锚点 + 轮询间隔上报。回包新增顶层键 picked_at（任务真正
 * 取走的 epoch 秒）与 poll_gap（上次取任务回包→本次取走的秒数）；旧平台忽略未知键，
 * 平台 v0.20+ 落 device_tasks.picked_at/poll_gap_sec（迁移 035）并优先用真实锚点算延迟。 */
#define TASK_POLL_BASE 2u
#define TASK_POLL_CAP 10u
#define TASK_LONGPOLL_WAIT 18u
#define TR_POLL_BASE 5u
#define TR_POLL_CAP 60u
/* v46：remote.conf 热重载配置（结构体 + 锁）。解析结果先填暂存结构，完整有效才锁内整体切换；
 * 读取线程发请求前锁内快照到本地，不在锁内发 HTTP。 */
typedef struct {
    char platform_url[160];
    char device_token[160];
    char device_id[64];
    int  poll_interval;
    int  tls_mode;            /* -1 auto, 0 off, 1 on（remote.conf tls_verify） */
    char ca_bundle_path[160];
    bool tls_verify_on;
} RemoteConf;
static RemoteConf g_conf;
static Mutex g_conf_mtx;
static volatile bool g_conf_reload_req = false;    /* 401：下一轮强制重读 */
static s64  g_conf_file_size = -1;
static u64  g_conf_file_mtime = 0;
static char g_conf_file_hash[65] = "";
static volatile u32 g_task_interval_s = TASK_POLL_BASE;
static volatile u32 g_tr_interval_s = TR_POLL_BASE;
static volatile bool g_wake_pending = false;
/* v40：SD 挂载/空间状态（心跳与 PING 透出；传输写盘前置检测用） */
static volatile u8 g_sd_mounted = 0;
static volatile u64 g_sd_total = 0, g_sd_free = 0;
/* v41：平台任务进程内调度（不经回环 8099 TCP）；命令回包同时收集到内存缓冲，
 * 长任务下载/安装期间命令通道抖动不再误报 `ERR no response`。
 * v42：仅捕获进程内任务（c < 0）的回包，避免并发的 8099 查询（如 PING）把回包
 * 混入任务响应缓冲；同时覆盖 tseed_manage.cpp 直接调用 tseed_send 的 say()。
 * v47：捕获缓冲由 8 KiB 扩到 64 KiB——旧 8192 B 在全量 APP LIST 枚举中途截断
 * （任务 #56 回包 len=8191，字母序止于 `010060f0…`，2048 测试标题未入快照）。
 * 静态 BSS 全局缓冲，不在线程栈上申请；捕获仍只认 c < 0，不混并发 PONG。 */
#define DISP_SINK_CAP (64 * 1024)
static char g_disp_sink[DISP_SINK_CAP];
static size_t g_disp_sink_len = 0;
static volatile int g_disp_capture = 0;

/* v45：主动崩溃日志上报。
 * 只在本 sysmodule 自己的转储（/atmosphere/crash_reports，文件名前缀为本 Program ID）里
 * 找未上报的一份；头部限长 CRASH_MAX_BYTES，随下一次心跳附带；心跳 200 后写 SD 标记去重，
 * 网络失败保留待上报、下轮重试。扫描/读取在 poll 线程内一次性完成，不放大栈、不阻塞心跳。 */
#define CRASH_DUMP_DIR   "/atmosphere/crash_reports"
#define CRASH_MARK_PATH  "/switch/agent/crash_reported.mark"
#define CRASH_MAX_BYTES  (16 * 1024)
#define CRASH_OWN_PID    "010000000000bda2"
static volatile bool g_crash_have = false;
static char g_crash_text[CRASH_MAX_BYTES + 1];
static char g_crash_name[FS_MAX_PATH];

static unsigned char lowerc(unsigned char c) {
    return (c >= 'A' && c <= 'Z') ? (unsigned char)(c + 32) : c;
}

/* 致命签名判定：错误码 2168-0002、结果码 0x4a8，或 abort/panic/fatal/crash 关键字。 */
static bool crashSignature(const char* t, size_t len) {
    if (!t || !len) return false;
    static const char* kw[] = {"2168-", "0x4a8", "abort", "panic", "fatal", "crash", NULL};
    char low[256];
    size_t n = len < sizeof(low) - 1 ? len : sizeof(low) - 1;
    for (size_t i = 0; i < n; i++) low[i] = (char)lowerc((unsigned char)t[i]);
    low[n] = 0;
    for (int k = 0; kw[k]; k++) if (strstr(low, kw[k])) return true;
    return false;
}

/* 转储文件名是否为本 sysmodule 的 Program ID（大小写不敏感包含匹配）。 */
static bool crashNameOwn(const char* name) {
    if (!name || !*name) return false;
    size_t n = strlen(name);
    if (n >= FS_MAX_PATH) return false;
    char low[FS_MAX_PATH];
    for (size_t i = 0; i < n; i++) low[i] = (char)lowerc((unsigned char)name[i]);
    low[n] = 0;
    return strstr(low, CRASH_OWN_PID) != NULL;
}

/* 清单（换行分隔）中是否已含指定转储名；忽略 token 两端 \r/空白。 */
static bool crashMarkContains(const char* mark, const char* name) {
    if (!mark || !*mark || !name || !*name) return false;
    const char* p = mark;
    while (*p) {
        const char* nl = strchr(p, '\n');
        size_t len = nl ? (size_t)(nl - p) : strlen(p);
        char token[FS_MAX_PATH]; size_t ti = 0;
        for (size_t i = 0; i < len; i++) {
            char c = p[i];
            if (c == '\r' || c == ' ' || c == '\t') continue;
            if (ti < sizeof(token) - 1) token[ti++] = c;
        }
        token[ti] = 0;
        if (token[0] && strcmp(token, name) == 0) return true;
        if (!nl) break;
        p = nl + 1;
    }
    return false;
}

/* 把已上报转储名并入清单：已存在则保持原样，否则换行追加；
 * 纯字符串拼接，不碰文件系统，便于宿主 C 边界测试。 */
static void crashMarkAppend(char* out, size_t outsz, const char* existing, const char* name) {
    if (!outsz) return;
    out[0] = 0;
    if (!name || !*name) return;
    if (crashMarkContains(existing, name)) {
        snprintf(out, outsz, "%s", existing ? existing : "");
        return;
    }
    if (!existing || !*existing) {
        snprintf(out, outsz, "%s", name);
        return;
    }
    snprintf(out, outsz, "%s\n%s", existing, name);
}

static void crashLoadMark(char* out, size_t outsz) {
    out[0] = 0;
    FsFileSystem sd; FsFile f;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) return;
    if (R_FAILED(fsFsOpenFile(&sd, CRASH_MARK_PATH, FsOpenMode_Read, &f))) { fsFsClose(&sd); return; }
    s64 sz = 0;
    if (R_FAILED(fsFileGetSize(&f, &sz)) || sz <= 0 || (u64)sz >= outsz) { fsFileClose(&f); fsFsClose(&sd); return; }
    u64 got = 0; fsFileRead(&f, 0, out, (u64)sz, FsReadOption_None, &got);
    fsFileClose(&f); fsFsClose(&sd);
    if (got > 0) out[got < outsz ? got : outsz - 1] = 0;
}

static void crashSaveMark(const char* name) {
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) return;
    char existing[FS_MAX_PATH] = "";
    crashLoadMark(existing, sizeof(existing));
    char merged[FS_MAX_PATH] = "";
    crashMarkAppend(merged, sizeof(merged), existing, name);
    if (!merged[0]) { fsFsClose(&sd); return; }
    fsFsCreateFile(&sd, CRASH_MARK_PATH, 0, 0);
    FsFile f;
    Result orc = fsFsOpenFile(&sd, CRASH_MARK_PATH, FsOpenMode_Write, &f);
    if (R_FAILED(orc)) {
        logf_("crash mark open 0x%08x", orc);
        fsFsClose(&sd);
        return;
    }
    /* 先把文件大小扩展到合并清单长度再写（参考 writerThread 先 SetSize 后 Write）；
     * 旧版先 SetSize(0) 直接 Write 会落成 0 字节标记。返回码记录到 sys25.log。 */
    u64 mlen = (u64)strlen(merged);
    Result src = fsFileSetSize(&f, (s64)mlen);
    Result wrc = R_FAILED(src) ? src : fsFileWrite(&f, 0, merged, mlen, 0);
    if (R_SUCCEEDED(wrc)) {
        Result frc = fsFileFlush(&f);
        if (R_FAILED(frc)) logf_("crash mark flush 0x%08x", frc);
    } else {
        logf_("crash mark write 0x%08x", wrc);
    }
    fsFileClose(&f);
    fsFsClose(&sd);
}

/* 扫描本 PID 未上报转储，取头部 ≤ CRASH_MAX_BYTES 待上报；返回是否有新现场。
 * 致命结果码 / Program ID 在转储头部；只读头部即可识别，无需拉整份大转储。 */
static bool crashScanNext(void) {
    char mark[FS_MAX_PATH]; crashLoadMark(mark, sizeof(mark));
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) return false;
    FsDir d;
    if (R_FAILED(fsFsOpenDirectory(&sd, CRASH_DUMP_DIR, FsDirOpenMode_ReadFiles, &d))) { fsFsClose(&sd); return false; }
    char cand[FS_MAX_PATH] = "";
    FsDirectoryEntry* ent = malloc(sizeof(FsDirectoryEntry));
    s64 nr = 0;
    while (ent && R_SUCCEEDED(fsDirRead(&d, &nr, 1, ent)) && nr > 0) {
        if (!crashNameOwn(ent->name)) continue;
        if (crashMarkContains(mark, ent->name)) continue;
        snprintf(cand, sizeof(cand), "%s", ent->name);
    }
    fsDirClose(&d); fsFsClose(&sd);
    if (!ent || !cand[0]) { free(ent); return false; }
    free(ent);
    /* 读头部 ≤ CRASH_MAX_BYTES；失败不保留脏候选，下轮重试。 */
    FsFileSystem sd2; FsFile f;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd2))) return false;
    char path[FS_MAX_PATH + 32]; snprintf(path, sizeof(path), "%s/%s", CRASH_DUMP_DIR, cand);
    if (R_FAILED(fsFsOpenFile(&sd2, path, FsOpenMode_Read, &f))) { fsFsClose(&sd2); return false; }
    s64 fsz = 0; fsFileGetSize(&f, &fsz);
    u64 want = fsz > (s64)CRASH_MAX_BYTES ? (u64)CRASH_MAX_BYTES : (u64)fsz;
    u64 got = 0;
    fsFileRead(&f, 0, g_crash_text, want, FsReadOption_None, &got);
    fsFileClose(&f); fsFsClose(&sd2);
    if (got == 0) return false;
    g_crash_text[got] = 0;
    if (!crashSignature(g_crash_text, (size_t)got)) {
        /* 无可识别信号：记为已处理，避免每轮重复扫描同一份良性转储。 */
        crashSaveMark(cand);
        return false;
    }
    snprintf(g_crash_name, sizeof(g_crash_name), "%s", cand);
    g_crash_have = true;
    return true;
}

/* 重新探测 SD 挂载状态与总/剩余空间；失败时清零并回填错误码。 */
static Result sdRefreshStatus(void) {
    FsFileSystem sd;
    Result rc = fsOpenSdCardFileSystem(&sd);
    if (R_FAILED(rc)) { g_sd_mounted = 0; g_sd_total = 0; g_sd_free = 0; return rc; }
    s64 tv = 0, fv = 0;
    fsFsGetTotalSpace(&sd, "/", &tv);
    fsFsGetFreeSpace(&sd, "/", &fv);
    g_sd_mounted = 1; g_sd_total = (u64)tv; g_sd_free = (u64)fv;
    fsFsClose(&sd);
    return 0;
}

/* 写盘前置检测：未挂载或剩余空间不足 need 字节时快速失败，回传明确错误，
 * 不再让上层落到笼统的 `ERR open 0x…`。need<=0 只查挂载。 */
static bool sdReadyForWrite(s64 need, char* msg, size_t msgl) {
    Result rc = sdRefreshStatus();
    if (R_FAILED(rc) || !g_sd_mounted) {
        snprintf(msg, msgl, "sd not mounted 0x%08x", (unsigned)rc);
        return false;
    }
    if (need > 0 && (u64)need > g_sd_free) {
        snprintf(msg, msgl, "sd free %llu < need %lld",
                 (unsigned long long)g_sd_free, (long long)need);
        return false;
    }
    return true;
}

static void applyTlsOpts(CURL* curl, const RemoteConf* c);
static void confSnapshot(RemoteConf* out);
static void jsonEscape(const char* in, char* out, size_t outsz);

static int  g_job_fd[QDEPTH]; static char* g_job_cmd[QDEPTH];
static int  g_job_head = 0, g_job_tail = 0, g_job_n = 0;

static bool udpSend(const char* buf, size_t len) {
    if (g_sock < 0) { g_send_ok = false; return false; }
    size_t off = 0;
    while (off < len) {
        size_t n = len - off; if (n > 1000) n = 1000;
        ssize_t r = sendto(g_sock, buf + off, n, 0, (struct sockaddr*)&g_peer, sizeof(g_peer));
        if (r <= 0) { g_send_ok = false; g_udperr = errno; return false; }
        off += (size_t)r;
    }
    g_send_ok = true; g_sent++; return true;
}
static void flushQ(void) { if (!g_ql) return; if (udpSend(g_q, g_ql)) g_ql = 0; }

void tseed_log_cb(const char* s);
static void logf_(const char* fmt, ...) {
    char line[512]; va_list ap; va_start(ap, fmt);
    int n = vsnprintf(line, sizeof(line) - 2, fmt, ap); va_end(ap);
    if (n < 0) return;
    line[n] = '\n'; line[n + 1] = 0; size_t len = (size_t)n + 1;
    svcOutputDebugString(line, len);
    mutexLock(&g_mtx);
    if (g_wql + len < sizeof(g_wq)) { memcpy(g_wq + g_wql, line, len); g_wql += len; }
    mutexUnlock(&g_mtx);
    if (!udpSend(line, len)) {
        mutexLock(&g_mtx);
        if (g_ql + len < sizeof(g_q)) { memcpy(g_q + g_ql, line, len); g_ql += len; }
        mutexUnlock(&g_mtx);
    }
}

static void setPeer(const char* ip) {
    if (!ip || !ip[0] || !strcmp(ip, "0.0.0.0")) return;
    mutexLock(&g_mtx);
    snprintf(g_peer_ip, sizeof(g_peer_ip), "%s", ip);
    memset(&g_peer, 0, sizeof(g_peer));
    g_peer.sin_family = AF_INET; g_peer.sin_port = htons(PEER_PORT);
    inet_pton(AF_INET, ip, &g_peer.sin_addr);
    mutexUnlock(&g_mtx);
}

static void writerThread(void* arg) {
    (void)arg; svcSleepThread(60ULL * 1000000000ULL);
    FsFileSystem sd;
    Result rc = fsOpenSdCardFileSystem(&sd);
    g_wrc = rc; if (R_FAILED(rc)) return;
    g_w_sd = true;
    fsFsCreateFile(&sd, LOG_PATH, 0, 0);
    logf_("writer: sd ok"); flushQ();
    while (true) {
        char* buf = malloc(4096);
        if (!buf) { svcSleepThread(3000ULL * 1000000ULL); continue; }
        size_t n;
        mutexLock(&g_mtx);
        n = g_wql < 4096 ? g_wql : 4096;
        memcpy(buf, g_wq, n); memmove(g_wq, g_wq + n, g_wql - n); g_wql -= n;
        mutexUnlock(&g_mtx);
        if (!n) { free(buf); svcSleepThread(2000ULL * 1000000ULL); continue; }
        FsFile f; rc = fsFsOpenFile(&sd, LOG_PATH, FsOpenMode_Write, &f);
        if (R_SUCCEEDED(rc)) {
            s64 size = 0; rc = fsFileGetSize(&f, &size);
            if (R_SUCCEEDED(rc)) rc = fsFileSetSize(&f, size + (s64)n);
            if (R_SUCCEEDED(rc)) rc = fsFileWrite(&f, size, buf, n, 0);
            if (R_SUCCEEDED(rc)) rc = fsFileFlush(&f);
            fsFileClose(&f);
        }
        g_wrc = rc; g_w_ok = R_SUCCEEDED(rc);
        if (g_w_ok) g_lines++;
        free(buf);
    }
}

static int recvLine(int c, char* out, int max) {
    int i = 0;
    while (i < max - 1) {
        char ch; int r = recv(c, &ch, 1, 0);
        if (r <= 0) return -1;
        if (ch == '\n') break;
        if (ch != '\r') out[i++] = ch;
    }
    out[i] = 0; return i;
}
void tseed_send(int c, const char* p, long n) {
    /* v42：只有进程内任务 dispatch(-1, ...) 的回包进入收集缓冲；普通 8099 连接
     * （c >= 0）始终直写 socket，且 tseed_manage 的 say() 也走同一捕获逻辑。 */
    if (c < 0 && g_disp_capture) {
        size_t room = sizeof(g_disp_sink) - 1 - g_disp_sink_len;
        if (n > (long)room) n = (long)room;
        if (n > 0) {
            memcpy(g_disp_sink + g_disp_sink_len, p, (size_t)n);
            g_disp_sink_len += (size_t)n;
            g_disp_sink[g_disp_sink_len] = 0;
        }
        return;
    }
    long off = 0;
    while (off < n) { int r = send(c, p + off, (size_t)(n - off), 0); if (r <= 0) return; off += r; }
}

/* v41/v42：命令回包写出统一走 tseed_send，捕获逻辑按 c<0 判定。 */
static void dispSend(int c, const char* p, long n) {
    tseed_send(c, p, n);
}
static void setRecvTimeout(int c, int sec) {
    struct timeval tv; tv.tv_sec = sec; tv.tv_usec = 0;
    setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
}
static void rebootNow(void) {
#ifdef HAVE_BPC
    bpcInitialize(); bpcRebootSystem();
#else
    spsmInitialize(); spsmShutdown(true);
#endif
    svcSleepThread(2000000000ULL);
}

static bool putFile(FsFileSystem* sd, int c, const char* path, long size, char* msg, size_t msgl) {
    FsFile f;
    Result rc = fsFsCreateFile(sd, path, 0, 0);
    logf_("put: create 0x%08x", rc);
    rc = fsFsOpenFile(sd, path, FsOpenMode_Write, &f);
    if (R_FAILED(rc)) { snprintf(msg, msgl, "open 0x%08x", rc); logf_("put: %s", msg); flushQ(); return false; }
    logf_("put: opened, want %ld", size); flushQ();
    fsFileSetSize(&f, (s64)size);
    char* buf = malloc(32768);
    if (!buf) { fsFileClose(&f); snprintf(msg, msgl, "nomem"); return false; }
    long off = 0; int mark = 0;
    while (off < size) {
        int want = (size - off) > 32768 ? 32768 : (int)(size - off);
        int got = recv(c, buf, want, 0);
        if (got <= 0) { snprintf(msg, msgl, "recv @%ld", off); logf_("put: recv fail @%ld", off); flushQ(); free(buf); fsFileClose(&f); return false; }
        rc = fsFileWrite(&f, off, buf, got, 0);
        if (R_FAILED(rc)) { snprintf(msg, msgl, "write 0x%08x @%ld", rc, off); logf_("put: %s", msg); flushQ(); free(buf); fsFileClose(&f); return false; }
        off += got;
        if (off * 100 / size >= mark + 25) { mark = (int)(off * 100 / size); logf_("put: %d%% %ld/%ld", mark, off, size); flushQ(); }
    }
    logf_("put: written, flush"); flushQ();
    rc = fsFileFlush(&f);
    logf_("put: flush 0x%08x", rc);
    fsFileClose(&f); free(buf);
    snprintf(msg, msgl, "rc=0x%08x", rc);
    logf_("put: done %s size=%ld", msg, size); flushQ();
    return R_SUCCEEDED(rc);
}

static void getOn(int c, FsFileSystem* sd, const char* path, s64 off, s64 want) {
    FsFile f;
    Result rc = fsFsOpenFile(sd, path, FsOpenMode_Read, &f);
    if (R_FAILED(rc)) { char m[96]; int n = snprintf(m, sizeof(m), "ERR open 0x%08x\n", rc); dispSend(c, m, n); return; }
    s64 fsz = 0; fsFileGetSize(&f, &fsz);
    if (off < 0) off = 0;
    if (off > fsz) off = fsz;
    if (want <= 0 || off + want > fsz) want = fsz - off;
    char hdr[80]; int hn = snprintf(hdr, sizeof(hdr), "OK %ld %ld\n", (long)off, (long)want);
    dispSend(c, hdr, hn);
    char* buf = malloc(16384); s64 done = 0;
    while (buf && done < want) {
        long n = (want - done) > 16384 ? 16384 : (long)(want - done);
        u64 rd = 0;
        if (R_FAILED(fsFileRead(&f, off + done, buf, n, 0, &rd)) || rd == 0) break;
        dispSend(c, buf, (long)rd); done += (s64)rd;
    }
    free(buf); fsFileClose(&f);
}

static void lsOn(int c, FsFileSystem* sd, const char* path) {
    FsDir d;
    Result rc = fsFsOpenDirectory(sd, path, FsDirOpenMode_ReadFiles | FsDirOpenMode_ReadDirs, &d);
    if (R_FAILED(rc)) { char m[96]; int n = snprintf(m, sizeof(m), "ERR open 0x%08x\n", rc); dispSend(c, m, n); return; }
    dispSend(c, "OK\n", 3);
    char* line = malloc(512);
    FsDirectoryEntry* ent = malloc(sizeof(FsDirectoryEntry));
    s64 nr = 0;
    while (line && ent && R_SUCCEEDED(fsDirRead(&d, &nr, 1, ent))) {
        if (nr <= 0) break;
        int n = snprintf(line, 512, "%s%s %ld\n", ent->type == FsDirEntryType_Dir ? "D " : "F ", ent->name, (long)ent->file_size);
        dispSend(c, line, n);
    }
    free(ent); free(line);
    fsDirClose(&d);
    dispSend(c, "END\n", 4);
}

static void cmdGet(int c, const char* path, s64 off, s64 want) {
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { dispSend(c, "ERR sd\n", 7); return; }
    getOn(c, &sd, path, off, want);
    fsFsClose(&sd);
}

static void cmdLs(int c, const char* path) {
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { dispSend(c, "ERR sd\n", 7); return; }
    lsOn(c, &sd, path);
    fsFsClose(&sd);
}

/* NAND（系统内存）user 分区：相册存在这里时，SD 卡上看不到 */
static void cmdGetNand(int c, const char* path, s64 off, s64 want) {
    FsFileSystem fs;
    Result rc = fsOpenBisFileSystem(&fs, FsBisPartitionId_User, "");
    if (R_FAILED(rc)) { char m[96]; int n = snprintf(m, sizeof(m), "ERR nand 0x%08x\n", rc); dispSend(c, m, n); return; }
    getOn(c, &fs, path, off, want);
    fsFsClose(&fs);
}

static void cmdLsNand(int c, const char* path) {
    FsFileSystem fs;
    Result rc = fsOpenBisFileSystem(&fs, FsBisPartitionId_User, "");
    if (R_FAILED(rc)) { char m[96]; int n = snprintf(m, sizeof(m), "ERR nand 0x%08x\n", rc); dispSend(c, m, n); return; }
    lsOn(c, &fs, path);
    fsFsClose(&fs);
}

static void cmdCopy(int c, const char* src, const char* dst) {
    FsFileSystem sd; FsFile fs, fd;
    Result rc = fsOpenSdCardFileSystem(&sd);
    if (R_FAILED(rc)) { dispSend(c, "ERR sd\n", 7); return; }
    rc = fsFsOpenFile(&sd, src, FsOpenMode_Read, &fs);
    if (R_FAILED(rc)) { char m[96]; int n = snprintf(m, sizeof(m), "ERR src 0x%08x\n", rc); fsFsClose(&sd); dispSend(c, m, n); return; }
    s64 total = 0; fsFileGetSize(&fs, &total);
    logf_("cpy: src=%s total=%ld", src, (long)total); flushQ();
    fsFsCreateFile(&sd, dst, 0, 0);
    rc = fsFsOpenFile(&sd, dst, FsOpenMode_Write, &fd);
    if (R_FAILED(rc)) { char m[96]; int n = snprintf(m, sizeof(m), "ERR dst 0x%08x\n", rc); fsFileClose(&fs); fsFsClose(&sd); dispSend(c, m, n); return; }
    rc = fsFileSetSize(&fd, total);
    logf_("cpy: setsize %ld rc=0x%08x", (long)total, rc); flushQ();
    char* buf = malloc(32768);
    s64 off = 0; bool ok = true; Result rr = 0, wr = 0;
    while (buf && off < total) {
        long n = (total - off) > 32768 ? 32768 : (long)(total - off);
        u64 rd = 0;
        rr = fsFileRead(&fs, off, buf, n, 0, &rd);
        if (R_FAILED(rr) || rd == 0) { ok = false; logf_("cpy: read 0x%08x rd=%ld @%ld", rr, (long)rd, (long)off); break; }
        wr = fsFileWrite(&fd, off, buf, rd, 0);
        if (R_FAILED(wr)) { ok = false; logf_("cpy: write 0x%08x rd=%ld @%ld", wr, (long)rd, (long)off); break; }
        off += (s64)rd;
    }
    logf_("cpy: written %ld/%ld, flushing", (long)off, (long)total); flushQ();
    rc = fsFileFlush(&fd);
    logf_("cpy: flush 0x%08x", rc); flushQ();
    fsFileClose(&fd); fsFileClose(&fs); fsFsClose(&sd); free(buf);
    char m[160]; int n = snprintf(m, sizeof(m), ok ? "OK %ld\n" : "ERR copy @%ld rr=0x%08x wr=0x%08x\n", (long)off, rr, wr);
    dispSend(c, m, n);
}


/* ---------------- DL: 最小 HTTP/1.1 客户端（无 TLS） ---------------- */

static void urlSplit(const char* url, char* host, size_t hl, int* port, char* path, size_t pl) {
    const char* p = url;
    if (!strncmp(p, "http://", 7)) p += 7;
    const char* slash = strchr(p, '/');
    size_t hn = slash ? (size_t)(slash - p) : strlen(p);
    if (hn >= hl) hn = hl - 1;
    memcpy(host, p, hn); host[hn] = 0;
    *port = 80;
    char* colon = strchr(host, ':');
    if (colon) { *colon = 0; *port = atoi(colon + 1); }
    if (slash) snprintf(path, pl, "%s", slash); else snprintf(path, pl, "/");
}

static int httpConnect(const char* host, int port) {
    struct sockaddr_in a; memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET; a.sin_port = htons((u16)port);
    a.sin_addr.s_addr = inet_addr(host);
    if (a.sin_addr.s_addr == INADDR_NONE) {
        struct hostent* he = gethostbyname(host);
        if (!he || !he->h_addr_list[0]) return -1;
        memcpy(&a.sin_addr, he->h_addr_list[0], 4);
    }
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) return -1;
    if (connect(s, (struct sockaddr*)&a, sizeof(a)) < 0) { close(s); return -1; }
    struct timeval tv; tv.tv_sec = 15; tv.tv_usec = 0;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    return s;
}

/* 下载 url 到 path；off>0 时用 Range 续传。msg 回填结果概要。 */
static bool curlDownload(const char* url, const char* path, s64 off, const char* token, char* msg, size_t msgl);

/* v41：瞬时网络错误自动重试并从断点 Range 续传。
 * 可重试 curl 码：7 连不上 / 18 文件截断 / 28 超时 / 52 空响应 / 56 接收错误 /
 * 35 TLS 握手错误；HTTP 429/5xx 按瞬时处理。每轮以当前已落盘大小发 Range，
 * 服务端忽略 Range 返回 200 则清空从头重下；重试耗尽才回原有错误格式。
 * 失败/中途断流保留部分文件（不覆盖已有完整文件），供后续 Range 续传。 */
#define CURL_DL_MAX_ATTEMPTS 6
#define HTTP_DL_MAX_ATTEMPTS 6

static bool curlTransientCrc(CURLcode crc) {
    switch (crc) {
        case CURLE_COULDNT_CONNECT:
        case CURLE_PARTIAL_FILE:
        case CURLE_OPERATION_TIMEDOUT:
        case CURLE_GOT_NOTHING:
        case CURLE_RECV_ERROR:
        case CURLE_SSL_CONNECT_ERROR:
            return true;
        default:
            return false;
    }
}

static bool httpTransientCode(long code) {
    return code == 429 || code == 500 || code == 502 || code == 503 || code == 504;
}

static void dlBackoff(int attempt) {
    /* 2/4/8/15/30s 指数退避，封顶 30s。 */
    static const u64 delays[] = {2, 4, 8, 15, 30};
    u64 sec = delays[attempt < 5 ? attempt : 4];
    svcSleepThread(sec * 1000000000ULL);
}

static bool httpDownload(const char* url, const char* path, s64 off, const char* token, char* msg, size_t msgl) {
    if (!strncasecmp(url, "https://", 8)) return curlDownload(url, path, off, token, msg, msgl);
    char host[128], rpath[512]; int port = 80;
    urlSplit(url, host, sizeof(host), &port, rpath, sizeof(rpath));

    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { snprintf(msg, msgl, "sd open fail"); return false; }
    fsFsCreateFile(&sd, path, 0, 0);

    bool ok = false;
    s64 resume = off;
    for (int attempt = 0; attempt < HTTP_DL_MAX_ATTEMPTS; attempt++) {
        logf_("dl: %s:%d%s off=%ld attempt=%d", host, port, rpath, (long)resume, attempt); flushQ();
        int s = httpConnect(host, port);
        if (s < 0) {
            snprintf(msg, msgl, "connect errno=%d", errno);
            if (attempt + 1 < HTTP_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
            break;
        }
        FsFile f;
        Result rc_open = fsFsOpenFile(&sd, path, FsOpenMode_Write, &f);
        if (R_FAILED(rc_open)) { snprintf(msg, msgl, "open 0x%08x", rc_open); close(s); break; }
        /* 续传偏移 = 上一轮实际落盘字节数；文件可能被预分配成全尺寸，不能用文件大小当断点。 */
        s64 base = resume;

        char req[960];
        char auth_hdr[230] = "";
        if (token && *token) snprintf(auth_hdr, sizeof(auth_hdr), "X-Device-Token: %s\r\n", token);
        int n = snprintf(req, sizeof(req),
            "GET %s HTTP/1.1\r\nHost: %s\r\n%sRange: bytes=%ld-\r\nConnection: close\r\nUser-Agent: tseed/1\r\n\r\n",
            rpath, host, auth_hdr, (long)base);
        if (send(s, req, n, 0) != n) {
            snprintf(msg, msgl, "send errno=%d", errno);
            fsFileClose(&f); close(s);
            if (attempt + 1 < HTTP_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
            break;
        }

        char* hb = malloc(8192);
        char* buf = malloc(65536);
        if (!hb || !buf) {
            snprintf(msg, msgl, "nomem");
            fsFileClose(&f); close(s); free(hb); free(buf); break;
        }

        /* 读响应头 */
        size_t hl = 0; int hdr_end = -1;
        while (hl < 8191) {
            int r = recv(s, hb + hl, (int)(8191 - hl), 0);
            if (r <= 0) break;
            hl += (size_t)r;
            hb[hl] = 0;
            char* e = strstr(hb, "\r\n\r\n");
            if (e) { hdr_end = (int)(e - hb) + 4; break; }
        }
        if (hdr_end < 0) {
            snprintf(msg, msgl, "no header (%u B)", (unsigned)hl);
            fsFileClose(&f); close(s); free(hb); free(buf);
            if (attempt + 1 < HTTP_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
            break;
        }

        int status = 0;
        if (!strncmp(hb, "HTTP/1.", 7)) status = atoi(hb + 9);
        s64 clen = -1, total = -1;
        for (char* line = hb; line < hb + hdr_end; ) {
            char* nl = strstr(line, "\r\n");
            if (!nl) break;
            if (!strncasecmp(line, "Content-Length:", 15)) clen = atoll(line + 15);
            if (!strncasecmp(line, "Content-Range:", 14)) {
                char* sl = strchr(line, '/');
                if (sl) total = atoll(sl + 1);
            }
            line = nl + 2;
        }
        logf_("dl: status=%d clen=%ld total=%ld", status, (long)clen, (long)total); flushQ();

        /* 服务端忽略 Range 返回 200：清空文件，下一轮从头重下。 */
        if (status == 200 && base > 0) {
            logf_("dl: server ignored Range (200), restarting at 0"); flushQ();
            resume = 0;
            fsFileSetSize(&f, 0); fsFileClose(&f); close(s); free(hb); free(buf);
            if (attempt + 1 < HTTP_DL_MAX_ATTEMPTS) dlBackoff(attempt);
            continue;
        }
        if (status != 200 && status != 206) {
            snprintf(msg, msgl, "http %d", status);
            fsFileClose(&f); close(s); free(hb); free(buf);
            if (httpTransientCode(status) && attempt + 1 < HTTP_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
            break;
        }
        if (status == 206 && total <= 0) total = base + (clen > 0 ? clen : 0);
        if (clen < 0 && total > 0) clen = total - base;
        if (clen < 0) {
            snprintf(msg, msgl, "no length");
            fsFileClose(&f); close(s); free(hb); free(buf); break;
        }
        if (!sdReadyForWrite(base + clen, msg, msgl)) {
            fsFileClose(&f); close(s); free(hb); free(buf); break;
        }

        Result rc = fsFileSetSize(&f, base + clen);
        if (R_FAILED(rc)) {
            snprintf(msg, msgl, "setsize 0x%08x", rc);
            fsFileClose(&f); close(s); free(hb); free(buf); break;
        }

        g_dl_done = 0; g_dl_total = (u64)clen; g_dl_state = 1;

        s64 got = 0; int mark = -1; bool dl_ok = true;
        /* 头部之后可能已经带了一部分正文 */
        int pre = (int)hl - hdr_end;
        while (true) {
            int avail = pre > 0 ? pre : recv(s, buf, 65536, 0);
            char* src = pre > 0 ? hb + hdr_end : buf;
            if (avail <= 0) break;
            if (got + avail > clen) avail = (int)(clen - got);
            if (avail > 0) {
                rc = fsFileWrite(&f, base + got, src, avail, 0);
                if (R_FAILED(rc)) { snprintf(msg, msgl, "write 0x%08x @%ld", rc, (long)(base + got)); dl_ok = false; break; }
                got += avail;
                g_dl_done = (u64)(base + got);
                int pct = clen > 0 ? (int)(got * 100 / clen) : 0;
                if (pct >= mark + 10) { mark = pct; logf_("dl: %d%% %ld/%ld", pct, (long)got, (long)clen); flushQ(); }
            }
            pre = 0;
            if (got >= clen) break;
        }
        fsFileFlush(&f);
        /* 截断/断流：把文件裁回实际落盘字节数并保留，下一轮从该断点续传。 */
        s64 written = base + got;
        if (!(dl_ok && got == clen)) fsFileSetSize(&f, written);
        fsFileClose(&f); close(s); free(hb); free(buf);
        g_dl_state = dl_ok && got == clen ? 2 : 3;
        logf_("dl: done %ld/%ld state=%d attempt=%d", (long)got, (long)clen, g_dl_state, attempt); flushQ();
        if (dl_ok && got == clen) {
            snprintf(msg, msgl, "%ld %ld", (long)got, (long)(base + clen));
            ok = true; break;
        }
        resume = written;
        snprintf(msg, msgl, "short %ld/%ld", (long)got, (long)clen);
        if (attempt + 1 < HTTP_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
        break;
    }
    fsFsClose(&sd);
    return ok;
}

/* ---------------- v34：libcurl 下载（支持 HTTPS，PUSH 走平台票据链接时用） ---------------- */

typedef struct {
    FsFile f;
    s64 base;
    long status;
    long long clen;
    long long total;
    long long written;
    long long alloc;
} CurlDlCtx;

static size_t dlCurlWriteCb(char* ptr, size_t size, size_t nmemb, void* userdata) {
    CurlDlCtx* d = (CurlDlCtx*)userdata;
    size_t n = size * nmemb;
    if (n == 0) return 0;
    /* 代理可能用 chunked 编码、没有 Content-Length：写入前按需扩展文件大小，块内增长。 */
    long long need = d->base + d->written + (long long)n;
    if (need > d->alloc) {
        long long grow = d->alloc > 0 ? d->alloc * 2 : 1024 * 1024;
        long long cap = d->alloc > 0 ? d->alloc + 64LL * 1024 * 1024 : 1024 * 1024;
        if (grow > cap) grow = cap;
        if (grow < need) grow = need;
        Result rc = fsFileSetSize(&d->f, (s64)grow);
        if (R_FAILED(rc)) {
            logf_("cdl: setsize fail 0x%08x need=%lld", (unsigned)rc, need);
            flushQ();
            return 0;
        }
        d->alloc = grow;
    }
    size_t done = 0;
    while (done < n) {
        size_t chunk = (n - done) > 32768 ? 32768 : (n - done);
        Result rc = fsFileWrite(&d->f, d->base + (s64)d->written, ptr + done, chunk, 0);
        if (R_FAILED(rc)) {
            logf_("cdl: write fail 0x%08x @%lld chunk=%u n=%u", (unsigned)rc,
                  (long long)(d->base + d->written), (unsigned)chunk, (unsigned)n);
            fsFileSetSize(&d->f, (s64)(d->base + d->written));
            flushQ();
            return 0;
        }
        d->written += (long long)chunk;
        done += chunk;
    }
    g_dl_done = (u64)(d->base + d->written);
    int pct = d->total > 0 ? (int)((d->base + d->written) * 100 / d->total) : 0;
    if (pct >= 100 && d->total > 0) pct = 99;
    static int last_pct = -1;
    if (pct >= last_pct + 10) {
        last_pct = pct;
        logf_("cdl: %d%% %llu/%lld", pct, (unsigned long long)(d->base + d->written), d->total);
        flushQ();
    }
    return n;
}

static size_t dlCurlHeaderCb(char* buffer, size_t size, size_t nitems, void* userdata) {
    CurlDlCtx* d = (CurlDlCtx*)userdata;
    size_t n = size * nitems;
    char line[256];
    if (n >= sizeof(line)) n = sizeof(line) - 1;
    memcpy(line, buffer, n); line[n] = 0;
    if (!strncasecmp(line, "HTTP/", 5)) {
        const char* sp = strchr(line, ' ');
        d->status = sp ? atol(sp + 1) : 0;
        /* 服务端忽略 Range 返回 200 时，重置写入偏移，从头写 */
        if (d->status == 200 && d->base > 0) {
            d->base = 0;
            d->written = 0;
            g_dl_done = 0;
        }
    } else if (!strncasecmp(line, "Content-Length:", 15)) {
        d->clen = atoll(line + 15);
        if (d->total <= 0) d->total = d->base + (d->clen > 0 ? d->clen : 0);
        g_dl_total = (u64)(d->total > 0 ? d->total : 0);
        if (d->total > 0) {
            Result sr = fsFileSetSize(&d->f, (s64)d->total);
            if (R_SUCCEEDED(sr)) d->alloc = d->total;
            logf_("cdl: clen=%lld total=%lld setsize rc=0x%08x", d->clen, d->total, (unsigned)sr);
            flushQ();
        }
    } else if (!strncasecmp(line, "Content-Range:", 14)) {
        const char* sl = strchr(line, '/');
        if (sl) {
            long long tot = atoll(sl + 1);
            if (tot > 0) d->total = tot;
            g_dl_total = (u64)(tot > 0 ? tot : 0);
            if (d->total > 0) {
                Result sr = fsFileSetSize(&d->f, (s64)d->total);
                if (R_SUCCEEDED(sr)) d->alloc = d->total;
                logf_("cdl: crange total=%lld setsize rc=0x%08x", d->total, (unsigned)sr);
                flushQ();
            }
        }
    }
    return size * nitems;
}

static bool curlDownload(const char* url, const char* path, s64 off, const char* token, char* msg, size_t msgl) {
    if (!sdReadyForWrite(0, msg, msgl)) return false;
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { snprintf(msg, msgl, "sd open fail"); return false; }
    fsFsCreateFile(&sd, path, 0, 0);
    CURL* curl = curl_easy_init();
    if (!curl) { fsFsClose(&sd); snprintf(msg, msgl, "curl init"); return false; }
    RemoteConf dlc; confSnapshot(&dlc);
    /* v39：设备自鉴权端点（/api/devices/me/...）下载需带 X-Device-Token */
    struct curl_slist* headers = NULL;
    if (token && *token) {
        char hdr_token[230];
        snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", token);
        headers = curl_slist_append(headers, hdr_token);
        curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    }
    bool ok = false;
    s64 resume = off;
    for (int attempt = 0; attempt < CURL_DL_MAX_ATTEMPTS; attempt++) {
        FsFile f;
        Result rc_open = fsFsOpenFile(&sd, path, FsOpenMode_Write, &f);
        if (R_FAILED(rc_open)) { snprintf(msg, msgl, "open 0x%08x", (unsigned)rc_open); break; }
        /* 续传偏移 = 上一轮实际落盘字节数；文件可能被预分配成全尺寸，不能用文件大小当断点。 */
        s64 base = resume;

        CurlDlCtx ctx;
        memset(&ctx, 0, sizeof(ctx));
        ctx.f = f; ctx.base = base; ctx.status = 0; ctx.clen = -1; ctx.total = base > 0 ? base : -1; ctx.written = 0; ctx.alloc = base;
        g_dl_done = (u64)(base > 0 ? base : 0);
        g_dl_total = (u64)(base > 0 ? base : 0);
        g_dl_state = 1;

        curl_easy_setopt(curl, CURLOPT_URL, url);
        curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, dlCurlWriteCb);
        curl_easy_setopt(curl, CURLOPT_WRITEDATA, &ctx);
        curl_easy_setopt(curl, CURLOPT_HEADERFUNCTION, dlCurlHeaderCb);
        curl_easy_setopt(curl, CURLOPT_HEADERDATA, &ctx);
        curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 1L);
        curl_easy_setopt(curl, CURLOPT_MAXREDIRS, 4L);
        curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 15L);
        curl_easy_setopt(curl, CURLOPT_LOW_SPEED_LIMIT, 1L);
        curl_easy_setopt(curl, CURLOPT_LOW_SPEED_TIME, 60L);
        curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
        applyTlsOpts(curl, &dlc);
        curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
        curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
        curl_easy_setopt(curl, CURLOPT_RESUME_FROM_LARGE, (curl_off_t)(base > 0 ? base : 0));

        CURLcode crc = curl_easy_perform(curl);
        long code = 0;
        curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
        u64 written_now = (u64)(ctx.base + ctx.written);

        /* Range 不被支持 / 服务端忽略 Range 回 200：清空文件，下一轮从头重下。 */
        if (base > 0 && (crc == CURLE_RANGE_ERROR || code == 416 || (crc == CURLE_OK && code == 200))) {
            fsFileSetSize(&f, 0);
            fsFileClose(&f);
            logf_("cdl: range reset base=%ld code=%ld crc=%d attempt=%d", (long)base, code, (int)crc, attempt); flushQ();
            resume = 0;
            if (attempt + 1 < CURL_DL_MAX_ATTEMPTS) dlBackoff(attempt);
            continue;
        }

        bool transient = curlTransientCrc(crc) || httpTransientCode(code);
        if (crc != CURLE_OK || (code != 200 && code != 206)) {
            snprintf(msg, msgl, "http %ld rc=%d", code, (int)crc);
            g_dl_state = 3;
            s64 written = ctx.base + ctx.written;
            fsFileSetSize(&f, written);
            fsFileClose(&f);
            resume = written;
            logf_("cdl: fail %s attempt=%d transient=%d", msg, attempt, (int)transient); flushQ();
            if (transient && attempt + 1 < CURL_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
            break;
        }
        long long expect = ctx.clen >= 0 ? ctx.clen : -1;
        long long got = ctx.written;
        if (expect >= 0 && got != expect) {
            snprintf(msg, msgl, "short %lld/%lld", got, expect);
            g_dl_state = 3;
            s64 written = ctx.base + ctx.written;
            fsFileSetSize(&f, written);
            fsFileClose(&f);
            resume = written;
            logf_("cdl: %s attempt=%d", msg, attempt); flushQ();
            if (attempt + 1 < CURL_DL_MAX_ATTEMPTS) { dlBackoff(attempt); continue; }
            break;
        }
        Result rset = fsFileSetSize(&f, (s64)written_now);
        fsFileFlush(&f);
        fsFileClose(&f);
        long long tot = ctx.total > 0 ? ctx.total : (long long)written_now;
        snprintf(msg, msgl, "%llu %lld", (unsigned long long)written_now, tot);
        g_dl_total = (u64)tot;
        g_dl_done = written_now;
        g_dl_state = 2;
        logf_("cdl: done %llu/%lld code=%ld attempt=%d", (unsigned long long)written_now, tot, code, attempt); flushQ();
        (void)rset;
        ok = true;
        break;
    }
    curl_easy_setopt(curl, CURLOPT_RESUME_FROM_LARGE, (curl_off_t)0);
    if (headers) curl_slist_free_all(headers);
    curl_easy_cleanup(curl);
    fsFsClose(&sd);
    return ok;
}

void tseed_log_cb(const char* s) { logf_("%s", s); flushQ(); }

extern int tseed_probe_nsp(const char* path, char* out, int outsz);
extern int tseed_install_nsp(const char* path, char* out, int outsz);
extern int tseed_app_list(int c);
extern int tseed_app_uninstall(int c, u64 tid);
extern int tseed_app_name(int c, u64 tid);
extern int tseed_power(char* out, int outsz);
extern int tseed_shot(int c);

/* ---------------- v27：前台 TitleID / 自动休眠 / 目录树 ---------------- */

#define AWAKE_FLAG_PATH "/switch/agent/awake.flag"

/* 读当前前台应用 TitleID；无前台（桌面/相册）时填全 0。 */
static void fgTitleId(char* out, size_t outsz) {
    u64 pid = 0, tid = 0;
    if (R_SUCCEEDED(pmdmntInitialize())) {
        if (R_SUCCEEDED(pmdmntGetApplicationProcessId(&pid)) && pid)
            pmdmntGetProgramId(&tid, pid);
        pmdmntExit();
    }
    if (tid) snprintf(out, outsz, "%016llX", (unsigned long long)tid);
    else snprintf(out, outsz, "0000000000000000");
}

/* 关闭/开启自动休眠。真机实证：sysmodule 上下文 applet 接口返回 0x1159 不可用，
 * 关休眠走 spsm 服务命令 2 直连 IPC（真机探针 u8/u32/u64 入参均回 0x0）。 */
static Result setAutoSleep(bool disable) {
    Result rc = 0xf601;
    if (R_SUCCEEDED(spsmInitialize())) {
        u8 arg = disable ? 1 : 0;
        rc = serviceDispatchIn(spsmGetServiceSession(), 2, arg);
        spsmExit();
    }
    return rc;
}

/* D32/v43：目录树递归深度上限 4、每层最多下钻 32 个子目录；子路径缓冲改堆分配，
 * 不再在递归栈帧里放 32*FS_MAX_PATH（约 24 KiB），避免 taskThread 64 KiB 栈溢出。 */
#define TREE_MAX_DEPTH 4
#define TREE_MAX_CHILDREN 32

/* 递归目录树：每目录一行 `D <path> files=n dirs=m`，返回 0 或错误码。 */
static int treeWalk(int c, FsFileSystem* sd, const char* path, int depth, int maxDepth, int* lines) {
    if (maxDepth < 1) maxDepth = 1;
    if (maxDepth > TREE_MAX_DEPTH) maxDepth = TREE_MAX_DEPTH;
    FsDir d;
    Result rc = fsFsOpenDirectory(sd, path, FsDirOpenMode_ReadFiles | FsDirOpenMode_ReadDirs, &d);
    if (R_FAILED(rc)) return (int)rc;
    int files = 0, dirs = 0, nsub = 0;
    char (*subs)[FS_MAX_PATH] = NULL;
    if (depth < maxDepth) {
        subs = malloc((size_t)TREE_MAX_CHILDREN * sizeof(*subs));
    }
    FsDirectoryEntry ent; s64 nr = 0;
    while (R_SUCCEEDED(fsDirRead(&d, &nr, 1, &ent)) && nr > 0) {
        if (ent.type == FsDirEntryType_Dir) {
            dirs++;
            if (subs && depth < maxDepth && nsub < TREE_MAX_CHILDREN) {
                size_t plen = 0, elen = 0;
                while (plen < FS_MAX_PATH && path[plen]) plen++;
                while (elen < FS_MAX_PATH && ent.name[elen]) elen++;
                if (plen < FS_MAX_PATH && elen < FS_MAX_PATH && plen + 1 + elen < FS_MAX_PATH) {
                    memcpy(subs[nsub], path, plen);
                    subs[nsub][plen] = '/';
                    memcpy(subs[nsub] + plen + 1, ent.name, elen + 1);
                    nsub++;
                }
            }
        } else {
            files++;
        }
    }
    fsDirClose(&d);
    char line[600];
    int n = snprintf(line, sizeof(line), "D %s files=%d dirs=%d\n", path, files, dirs);
    if (n > 0) {
        if (n >= (int)sizeof(line)) n = (int)sizeof(line) - 1;
        dispSend(c, line, n);
    }
    (*lines)++;
    for (int i = 0; i < nsub; i++) treeWalk(c, sd, subs[i], depth + 1, maxDepth, lines);
    free(subs);
    return 0;
}

static void cmdTree(int c, const char* cmd) {
    char* path = malloc(FS_MAX_PATH); int depth = 1;
    int k = path ? sscanf(cmd + 5, "%767s %d", path, &depth) : 0;
    if (k < 1) { free(path); dispSend(c, "ERR args\n", 9); return; }
    if (depth < 1) depth = 1;
    if (depth > TREE_MAX_DEPTH) depth = TREE_MAX_DEPTH;
    FsFileSystem sd;
    Result rc = fsOpenSdCardFileSystem(&sd);
    if (R_FAILED(rc)) {
        free(path);
        char m[96]; int n = snprintf(m, sizeof(m), "TREE rc=0x%08x\n", rc);
        dispSend(c, m, n); return;
    }
    int lines = 0;
    int trc = treeWalk(c, &sd, path, 0, depth, &lines);
    if (trc != 0) {
        char m[96]; int n = snprintf(m, sizeof(m), "TREE rc=0x%08x\n", (unsigned)trc);
        if (n > 0) dispSend(c, m, n);
    }
    char end[96]; int n = snprintf(end, sizeof(end), "TREE END lines=%d\n", lines);
    if (n > 0) dispSend(c, end, n);
    fsFsClose(&sd); free(path);
}

static void cmdAwake(int c, const char* cmd) {
    const char* arg = cmd + 5;
    while (*arg == ' ') arg++;
    if (!*arg) {
        /* 查询：真机无该查询命令（0xf601），disabled 读不到，记 0（假象）。 */
        char r[128]; int n = snprintf(r, sizeof(r), "AWAKE rc=0x%08x disabled=0\n", 0xf601);
        dispSend(c, r, n); return;
    }
    bool on = !strcmp(arg, "ON");
    Result set_rc = setAutoSleep(on);
    Result is_rc = 0xf601;  /* 真机无查询命令 */
    char r[160]; int n = snprintf(r, sizeof(r),
        "AWAKE set_rc=0x%08x is_rc=0x%08x disabled=0\n", set_rc, is_rc);
    dispSend(c, r, n);
    logf_("awake: on rc=0x%08x is=0x%08x st=%d", set_rc, is_rc, (int)on);
}

/* APP EXIT：关闭前台应用。两条路径分别记录 init / pid / term rc；仅当取到非 0 pid
 * 才调 terminate，服务初始化被拒则 pid 留 0、不触发终止。
 * 状态分类（回传 `status=`）：
 *   no_foreground  两条路径都取不到前台 pid（桌面/无前台应用），未执行终止；
 *   exited         至少一条路径 terminate 返回 0（进程已被终止，强杀非干净退出）；
 *   failed         取到 pid 但 terminate 返回非 0，`rc=` 带明确错误码。
 * 已知行为：pglTerminateProcess 为直接终止进程，系统可能弹「软件已关闭」错误框，
 * 需按 OK 后回桌面；pmshell 在 sysmodule 上下文通常取不到 application pid，不可用。 */
static void cmdAppExit(int c) {
    Result pgl_init = pglInitialize();
    u64 pgl_pid = 0; Result pgl_term = 0xf601;
    bool pgl_got_pid = false;
    if (R_SUCCEEDED(pgl_init)) {
        if (R_SUCCEEDED(pglGetApplicationProcessId(&pgl_pid)) && pgl_pid) {
            pgl_got_pid = true;
            pgl_term = pglTerminateProcess(pgl_pid);
        }
        pglExit();
    }
    Result psh_init = pmshellInitialize();
    u64 psh_pid = 0; Result psh_term = 0xf601;
    bool psh_got_pid = false;
    if (R_SUCCEEDED(psh_init)) {
        if (R_SUCCEEDED(pmshellGetApplicationProcessIdForShell(&psh_pid)) && psh_pid) {
            psh_got_pid = true;
            psh_term = pmshellTerminateProcess(psh_pid);
        }
        pmshellExit();
    }

    const char* status;
    Result rc = 0;
    if (!pgl_got_pid && !psh_got_pid) {
        status = "no_foreground";
    } else if (R_SUCCEEDED(pgl_term) || R_SUCCEEDED(psh_term)) {
        status = "exited";
    } else {
        status = "failed";
        rc = R_FAILED(pgl_term) ? pgl_term : psh_term;
    }
    char r[320];
    int n = snprintf(r, sizeof(r),
        "APP EXIT status=%s rc=0x%08x pgl_init=0x%08x pgl_pid=0x%016llx pgl_term=0x%08x\n"
        "APP EXIT psh_init=0x%08x psh_pid=0x%016llx psh_term=0x%08x\n"
        "APP EXIT END\n",
        status, (unsigned)rc,
        pgl_init, (unsigned long long)pgl_pid, pgl_term,
        psh_init, (unsigned long long)psh_pid, psh_term);
    dispSend(c, r, n);
    logf_("appexit: status=%s rc=0x%08x pgl_init=0x%08x pgl_pid=%llx pgl_term=0x%08x | psh_init=0x%08x psh_pid=%llx psh_term=0x%08x",
        status, (unsigned)rc,
        pgl_init, (unsigned long long)pgl_pid, pgl_term,
        psh_init, (unsigned long long)psh_pid, psh_term);
}

/* v44：安全 RMDIR。只允许删除 `/switch/agent/` 下的空目录；禁止系统路径、根目录、
 * `..`/`.` 穿越、非空目录与文件。删除前先用 FS 枚举确认目录为空；不递归删除。
 * 返回 0 允许；非 0 时 reason 给出明确错误码（path_empty/path_scope/path_escape/
 * path_long）。 */
#define AGENT_DIR_PREFIX "/switch/agent/"
#define AGENT_DIR_ROOT "/switch/agent"

static int agentDirAllowed(const char* path, const char** reason) {
    if (!path || !path[0]) { *reason = "path_empty"; return 1; }
    size_t len = strlen(path);
    if (len >= FS_MAX_PATH) { *reason = "path_long"; return 4; }
    if (strcmp(path, AGENT_DIR_ROOT) == 0 ||
        strncmp(path, AGENT_DIR_PREFIX, strlen(AGENT_DIR_PREFIX)) != 0) {
        *reason = "path_scope"; return 2;
    }
    if (path[strlen(AGENT_DIR_PREFIX)] == 0) {  /* 尾随斜杠的 agent 根也禁止 */
        *reason = "path_scope"; return 2;
    }
    size_t i = 0;
    while (i < len && path[i] == '/') i++;  /* 跳过前导斜杠 */
    while (i < len) {
        size_t seg = i;
        while (i < len && path[i] != '/') i++;
        size_t n = i - seg;
        if (n == 0) { *reason = "path_escape"; return 3; }
        if (n == 2 && strncmp(path + seg, "..", 2) == 0) { *reason = "path_escape"; return 3; }
        if (n == 1 && path[seg] == '.') { *reason = "path_escape"; return 3; }
        if (memchr(path + seg, '\\', n) != NULL) { *reason = "path_escape"; return 3; }
        if (i < len) i++;  /* 跳过分隔符 */
    }
    return 0;
}

static void cmdRmdir(int c, const char* cmd) {
    char* path = malloc(512);
    if (!path) { dispSend(c, "RMDIR ERR mem\n", 14); return; }
    if (sscanf(cmd + 6, "%511s", path) != 1) {
        free(path); dispSend(c, "RMDIR ERR args\n", 14); return;
    }
    const char* reason = "";
    if (agentDirAllowed(path, &reason) != 0) {
        char r[128]; int n = snprintf(r, sizeof(r), "RMDIR ERR %s\n", reason);
        dispSend(c, r, n); free(path); return;
    }
    FsFileSystem sd;
    Result rc = fsOpenSdCardFileSystem(&sd);
    if (R_FAILED(rc)) {
        char r[128]; int n = snprintf(r, sizeof(r), "RMDIR ERR sd 0x%08x\n", (unsigned)rc);
        dispSend(c, r, n); free(path); return;
    }
    FsDirEntryType type = FsDirEntryType_File;
    Result trc = fsFsGetEntryType(&sd, path, &type);
    if (R_FAILED(trc)) {
        fsFsClose(&sd);
        char r[128]; int n = snprintf(r, sizeof(r), "RMDIR rc=0x%08x\n", (unsigned)trc);
        dispSend(c, r, n); free(path); return;
    }
    if (type != FsDirEntryType_Dir) {
        fsFsClose(&sd);
        dispSend(c, "RMDIR ERR notdir\n", 17); free(path); return;
    }
    FsDir d;
    Result orc = fsFsOpenDirectory(&sd, path, FsDirOpenMode_ReadFiles | FsDirOpenMode_ReadDirs, &d);
    if (R_FAILED(orc)) {
        fsFsClose(&sd);
        char r[128]; int n = snprintf(r, sizeof(r), "RMDIR rc=0x%08x\n", (unsigned)orc);
        dispSend(c, r, n); free(path); return;
    }
    s64 nr = 0; FsDirectoryEntry ent; int count = 0;
    while (R_SUCCEEDED(fsDirRead(&d, &nr, 1, &ent)) && nr > 0) { count++; }
    fsDirClose(&d);
    if (count > 0) {
        fsFsClose(&sd);
        dispSend(c, "RMDIR ERR nonempty\n", 19); free(path); return;
    }
    Result drc = fsFsDeleteDirectory(&sd, path);
    fsFsClose(&sd);
    char r[128]; int n = snprintf(r, sizeof(r), "RMDIR rc=0x%08x\n", (unsigned)drc);
    dispSend(c, r, n); free(path);
}

static void dispatch(int c, const char* cmd) {
    if (!strncmp(cmd, "PING", 4)) {
        char fg[17]; fgTitleId(fg, sizeof(fg));
        sdRefreshStatus();
        RemoteConf pc; confSnapshot(&pc);
        char r[640]; int n = snprintf(r, sizeof(r),
            "PONG v49 sd=%d sdfree=%llu sdtotal=%llu wok=%d lines=%u sent=%u ql=%u reopen=%u conns=%u jobs=%u peer=%s up=%d ue=%d up_s=%llu boot=%04x dl=%llu/%llu dst=%d fg=%s hb=%u/%u hbcode=%u tq=%u/%u rep=%u busy=%d last=%s ti=%u tri=%u tls=%s pa=%lld pg=%lld\n",
            (int)g_sd_mounted, (unsigned long long)g_sd_free, (unsigned long long)g_sd_total,
            (int)g_w_ok, g_lines, g_sent, (unsigned)g_ql, g_reopen, g_tcp_conns, g_worker_ok, g_peer_ip, (int)g_send_ok, g_udperr,
            (unsigned long long)((armGetSystemTick() - g_t0) / 19200000ULL), (unsigned)((g_t0 >> 8) & 0xFFFF),
            (unsigned long long)g_dl_done, (unsigned long long)g_dl_total, (int)g_dl_state, fg,
            (unsigned)g_hb_ok, (unsigned)g_hb_err, (unsigned)g_hb_code,
            (unsigned)g_task_polls, (unsigned)g_task_ok, (unsigned)g_task_rep, (int)g_task_busy, g_task_last,
            (unsigned)g_task_interval_s, (unsigned)g_tr_interval_s, pc.tls_verify_on ? "on" : "off",
            (long long)g_task_picked_at, (long long)g_task_poll_gap);
        dispSend(c, r, n);
    } else if (!strncmp(cmd, "DL ", 3)) {
        char* url = malloc(640); char* path = malloc(512); long o = 0;
        int k = (url && path) ? sscanf(cmd + 3, "%639s %511s %ld", url, path, &o) : 0;
        if (k >= 2) {
            char m[128] = "?";
            bool ok = httpDownload(url, path, (s64)o, NULL, m, sizeof(m));
            char r[192]; int n = snprintf(r, sizeof(r), ok ? "OK dl %s\n" : "ERR dl %s\n", m);
            dispSend(c, r, n);
        } else dispSend(c, "ERR args\n", 10);
        free(url); free(path);
    } else if (!strncmp(cmd, "NSPI ", 5)) {
        char* path = malloc(512);
        if (path && sscanf(cmd + 5, "%511s", path) == 1) {
            char m[256] = "?";
            int n = tseed_probe_nsp(path, m, sizeof(m));
            char r[320]; int k = snprintf(r, sizeof(r), "NSPI rc=%d %s\n", n, m);
            dispSend(c, r, k);
        } else dispSend(c, "ERR args\n", 10);
        free(path);
    } else if (!strncmp(cmd, "INFO", 4)) {
        u64 total = 0, freeb = 0;
        FsFileSystem sdi;
        if (R_SUCCEEDED(fsOpenSdCardFileSystem(&sdi))) {
            s64 tv = 0, fv = 0;
            fsFsGetTotalSpace(&sdi, "/", &tv);
            fsFsGetFreeSpace(&sdi, "/", &fv);
            total = (u64)tv; freeb = (u64)fv;
            fsFsClose(&sdi);
        }
        u32 ip = 0; nifmGetCurrentIpAddress(&ip);
        char r[320]; int n = snprintf(r, sizeof(r),
            "INFO v=25 ip=%u.%u.%u.%u sd_total=%llu sd_free=%llu up_s=%llu dl=%llu/%llu dst=%d\n",
            (unsigned)(ip & 0xFF), (unsigned)((ip >> 8) & 0xFF), (unsigned)((ip >> 16) & 0xFF), (unsigned)((ip >> 24) & 0xFF),
            (unsigned long long)total, (unsigned long long)freeb,
            (unsigned long long)((armGetSystemTick() - g_t0) / 19200000ULL),
            (unsigned long long)g_dl_done, (unsigned long long)g_dl_total, (int)g_dl_state);
        dispSend(c, r, n);
    } else if (!strncmp(cmd, "PUSH ", 5)) {
        char* url = malloc(640); char* path = malloc(512);
        int k = (url && path) ? sscanf(cmd + 5, "%639s %511s", url, path) : 0;
        if (k >= 1) {
            if (k < 2) snprintf(path, 512, "/switch/agent/push.nsp");
            s64 off0 = 0;
            {
                FsFileSystem sd0; FsFile tf;
                if (R_SUCCEEDED(fsOpenSdCardFileSystem(&sd0))) {
                    if (R_SUCCEEDED(fsFsOpenFile(&sd0, path, FsOpenMode_Read, &tf))) {
                        s64 sz = 0;
                        if (R_SUCCEEDED(fsFileGetSize(&tf, &sz)) && sz > 0) off0 = sz;
                        fsFileClose(&tf);
                    }
                    fsFsClose(&sd0);
                }
            }
            logf_("push: dl %s -> %s resume_from=%lld", url, path, (long long)off0); flushQ();
            char dm[128] = "?";
            bool dlok = httpDownload(url, path, off0, NULL, dm, sizeof(dm));
            if (!dlok) {
                char r[224]; int n = snprintf(r, sizeof(r), "ERR push dl %s\n", dm);
                dispSend(c, r, n);
                logf_("push: dl failed %s", dm); flushQ();
            } else {
                char im[192] = "?";
                int ir = tseed_install_nsp(path, im, sizeof(im));
                char r[352]; int n = snprintf(r, sizeof(r), "PUSH dl=%s install rc=%d %s\n", dm, ir, im);
                dispSend(c, r, n);
                logf_("push: install rc=%d %s", ir, im); flushQ();
            }
        } else dispSend(c, "ERR args\n", 10);
        free(url); free(path);
    } else if (!strncmp(cmd, "INSTALL ", 8)) {
        char* path = malloc(512);
        if (path && sscanf(cmd + 8, "%511s", path) == 1) {
            char m[192] = "?";
            logf_("install: started %s", path); flushQ();
            int n = tseed_install_nsp(path, m, sizeof(m));
            char r[288]; int k = snprintf(r, sizeof(r), "INSTALL rc=%d %s\n", n, m);
            dispSend(c, r, k);
            logf_("install: done rc=%d %s", n, m); flushQ();
        } else dispSend(c, "ERR args\n", 10);
        free(path);
    } else if (!strncmp(cmd, "REBOOT", 6)) {
        dispSend(c, "REBOOTING\n", 10); svcSleepThread(1200000000ULL); rebootNow();
    } else if (!strncmp(cmd, "PUT ", 4)) {
        char* path = malloc(512); long size = 0;
        if (path && sscanf(cmd + 4, "%511s %ld", path, &size) == 2 && size > 0) {
            FsFileSystem sd; char msg[128] = "?"; bool ok = false;
            Result rc = fsOpenSdCardFileSystem(&sd);
            if (R_FAILED(rc)) snprintf(msg, sizeof(msg), "sd 0x%08x", rc);
            else { ok = putFile(&sd, c, path, size, msg, sizeof(msg)); fsFsClose(&sd); }
            char r[192]; int n = snprintf(r, sizeof(r), ok ? "OK %s\n" : "ERR %s\n", msg);
            dispSend(c, r, n);
        } else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "GET ", 4) || !strncmp(cmd, "LOG ", 4)) {
        char* path = malloc(512); long o = 0, w = 0;
        int k = sscanf(cmd + 4, "%511s %ld %ld", path, &o, &w);
        if (path && k >= 1) cmdGet(c, path, k >= 2 ? o : 0, k >= 3 ? w : 0);
        else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "CPY ", 4)) {
        char* a = malloc(512); char* b = malloc(512);
        if (a && b && sscanf(cmd + 4, "%511s %511s", a, b) == 2) cmdCopy(c, a, b);
        else dispSend(c, "ERR args\n", 9);
        free(a); free(b);
    } else if (!strncmp(cmd, "GETN ", 4 + 1)) {
        char* path = malloc(512); long o = 0, w = 0;
        int k = sscanf(cmd + 5, "%511s %ld %ld", path, &o, &w);
        if (path && k >= 1) cmdGetNand(c, path, k >= 2 ? o : 0, k >= 3 ? w : 0);
        else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "LSN ", 4)) {
        char* path = malloc(512);
        if (path && sscanf(cmd + 4, "%511s", path) == 1) cmdLsNand(c, path);
        else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "LS ", 3)) {
        char* path = malloc(512);
        if (path && sscanf(cmd + 3, "%511s", path) == 1) cmdLs(c, path);
        else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "DEL ", 4)) {
        char* path = malloc(512); FsFileSystem sd;
        if (path && sscanf(cmd + 4, "%511s", path) == 1 && R_SUCCEEDED(fsOpenSdCardFileSystem(&sd))) {
            Result rc = fsFsDeleteFile(&sd, path);
            fsFsClose(&sd);
            char r[96]; int n = snprintf(r, sizeof(r), "DEL rc=0x%08x\n", rc); dispSend(c, r, n);
        } else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "PWR", 3)) {
        if (!strncmp(cmd + 3, " OFF", 4)) {
            dispSend(c, "SHUTTING DOWN\n", 14);
            svcSleepThread(1200000000ULL);
            if (R_SUCCEEDED(spsmInitialize())) spsmShutdown(false);
        } else {
            char pw[512]; tseed_power(pw, sizeof(pw)); dispSend(c, pw, (long)strlen(pw));
        }
    } else if (!strncmp(cmd, "APP LIST", 8)) {
        tseed_app_list(c);
    } else if (!strncmp(cmd, "APP NAME ", 9)) {
        char* ht = malloc(32); u64 tid = 0;
        if (ht && sscanf(cmd + 9, "%31s", ht) == 1) {
            tid = strtoull(ht, NULL, 16);
            tseed_app_name(c, tid);
        } else dispSend(c, "ERR args\n", 9);
        free(ht);
    } else if (!strncmp(cmd, "APP DEL ", 8)) {
        char* hextid = malloc(32); u64 tid = 0;
        if (hextid && sscanf(cmd + 8, "%31s", hextid) == 1) {
            tid = strtoull(hextid, NULL, 16);
            logf_("appdel: tid=%016llx", (unsigned long long)tid); flushQ();
            tseed_app_uninstall(c, tid);
        } else dispSend(c, "ERR args\n", 9);
        free(hextid);
    } else if (!strcmp(cmd, "APP EXIT")) {
        cmdAppExit(c);
    } else if (!strncmp(cmd, "TREE ", 5)) {
        cmdTree(c, cmd);
    } else if (!strcmp(cmd, "AWAKE") || !strncmp(cmd, "AWAKE ", 6)) {
        cmdAwake(c, cmd);
    } else if (!strncmp(cmd, "SHOT", 4)) {
        tseed_shot(c);
    } else if (!strncmp(cmd, "RMDIR ", 6)) {
        cmdRmdir(c, cmd);
    } else if (!strncmp(cmd, "MKDIR ", 6)) {
        char* path = malloc(512); FsFileSystem sd;
        if (path && sscanf(cmd + 6, "%511s", path) == 1 && R_SUCCEEDED(fsOpenSdCardFileSystem(&sd))) {
            Result rc = fsFsCreateDirectory(&sd, path);
            fsFsClose(&sd);
            char r[96]; int n = snprintf(r, sizeof(r), "MKDIR rc=0x%08x\n", rc); dispSend(c, r, n);
        } else dispSend(c, "ERR args\n", 9);
        free(path);
    } else if (!strncmp(cmd, "MV ", 3)) {
        char* ma = malloc(512); char* mb = malloc(512); FsFileSystem sd;
        if (ma && mb && sscanf(cmd + 3, "%511s %511s", ma, mb) == 2 && R_SUCCEEDED(fsOpenSdCardFileSystem(&sd))) {
            FsDirEntryType t; Result rc;
            if (R_SUCCEEDED(fsFsGetEntryType(&sd, ma, &t)) && t == FsDirEntryType_Dir) rc = fsFsRenameDirectory(&sd, ma, mb);
            else rc = fsFsRenameFile(&sd, ma, mb);
            fsFsClose(&sd);
            char r[96]; int n = snprintf(r, sizeof(r), "MV rc=0x%08x\n", rc); dispSend(c, r, n);
        } else dispSend(c, "ERR args\n", 9);
        free(ma); free(mb);
    } else dispSend(c, "ERR cmd\n", 8);
}

static void workerThread(void* arg) {
    (void)arg;
    while (true) {
        int c = -1; char* cmd = NULL;
        mutexLock(&g_qmtx);
        if (g_job_n > 0) { c = g_job_fd[g_job_head]; cmd = g_job_cmd[g_job_head]; g_job_head = (g_job_head + 1) % QDEPTH; g_job_n--; }
        mutexUnlock(&g_qmtx);
        if (c < 0) { svcSleepThread(100ULL * 1000000ULL); continue; }
        setRecvTimeout(c, 30);
        snprintf(g_lastcmd, sizeof(g_lastcmd), "%s", cmd);
        logf_("job: %s", cmd); flushQ();
        dispatch(c, cmd);
        g_worker_ok++;
        free(cmd);
        svcSleepThread(100ULL * 1000000ULL);
        shutdown(c, SHUT_RDWR); close(c);
    }
}

static void tcpThread(void* arg) {
    (void)arg; svcSleepThread(5ULL * 1000000000ULL);
    while (true) {
        int l = socket(AF_INET, SOCK_STREAM, 0);
        if (l < 0) { svcSleepThread(3000000000ULL); continue; }
        int yes = 1; setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
        struct sockaddr_in a; memset(&a, 0, sizeof(a));
        a.sin_family = AF_INET; a.sin_port = htons(TCP_PORT); a.sin_addr.s_addr = INADDR_ANY;
        if (bind(l, (struct sockaddr*)&a, sizeof(a)) < 0 || listen(l, 4) < 0) {
            close(l); svcSleepThread(5000000000ULL); continue;
        }
        logf_("tcp: listen %d ok", TCP_PORT); flushQ();
        int errs = 0;
        while (true) {
            struct sockaddr_in ca; socklen_t cl = sizeof(ca);
            int c = accept(l, (struct sockaddr*)&ca, &cl);
            if (c < 0) {
                if ((errs % 10) == 0) { logf_("accept err errno=%d n=%d", errno, errs); flushQ(); }
                if (++errs > 60) break;
                svcSleepThread(200ULL * 1000000ULL); continue;
            }
            errs = 0; g_tcp_conns++;
            char ip[64] = {0};
            inet_ntop(AF_INET, &ca.sin_addr, ip, sizeof(ip));
            setPeer(ip);
            setRecvTimeout(c, 3);
            char cmd[512];
            if (recvLine(c, cmd, sizeof(cmd)) <= 0) { close(c); continue; }
            if (!strncmp(cmd, "PING", 4) || !strncmp(cmd, "REBOOT", 6)) {
                dispatch(c, cmd);
                svcSleepThread(100ULL * 1000000ULL);
                shutdown(c, SHUT_RDWR); close(c);
                continue;
            }
            bool queued = false;
            mutexLock(&g_qmtx);
            if (g_job_n < QDEPTH) {
                char* cp = malloc(strlen(cmd) + 1);
                if (cp) {
                    strcpy(cp, cmd);
                    g_job_fd[g_job_tail] = c; g_job_cmd[g_job_tail] = cp;
                    g_job_tail = (g_job_tail + 1) % QDEPTH; g_job_n++;
                    queued = true;
                }
            }
            mutexUnlock(&g_qmtx);
            if (!queued) { dispSend(c, "BUSY\n", 5); shutdown(c, SHUT_RDWR); close(c); }
        }
        close(l);
    }
}

/* ---------------- v29/v46：平台远程接入（remote.conf 出站心跳；v46 热重载） ---------------- */

#define REMOTE_CONF_PATH "/switch/agent/remote.conf"

static void trimValue(char* s) {
    size_t n = strlen(s);
    while (n > 0 && (s[n-1] == '\n' || s[n-1] == '\r' || s[n-1] == ' ' || s[n-1] == '\t')) s[--n] = 0;
    char* p = s;
    while (*p == ' ' || *p == '\t') p++;
    if (p != s) memmove(s, p, strlen(p) + 1);
}

/* 纯函数：解析 remote.conf 文本到 staged。注释/空行/CRLF 容忍、字段裁剪；
 * 只有 platform_url 与 token 均非空才返回 true（完整有效）。不碰 SD/网络/全局状态，
 * 便于宿主机 C 测试直接覆盖；返回 false 时调用方必须保留旧配置。 */
static bool confParseText(const char* text, RemoteConf* staged) {
    if (!text) return false;
    char buf[2048];
    if (strlen(text) >= sizeof(buf) - 1) return false;
    memset(staged, 0, sizeof(*staged));
    snprintf(staged->ca_bundle_path, sizeof(staged->ca_bundle_path), "/switch/agent/ca-bundle.crt");
    staged->poll_interval = 15;
    staged->tls_mode = -1;
    snprintf(buf, sizeof(buf), "%s", text);
    char* line = buf;
    while (line && *line) {
        char* nl = strchr(line, '\n');
        if (nl) *nl = 0;
        trimValue(line);
        if (*line && *line != '#' && *line != ';') {
            char* eq = strchr(line, '=');
            if (eq) {
                *eq = 0;
                char* k = line; char* v = eq + 1;
                trimValue(k); trimValue(v);
                if (!strcmp(k, "platform_url")) {
                    snprintf(staged->platform_url, sizeof(staged->platform_url), "%s", v);
                } else if (!strcmp(k, "token")) {
                    snprintf(staged->device_token, sizeof(staged->device_token), "%s", v);
                } else if (!strcmp(k, "device_id")) {
                    snprintf(staged->device_id, sizeof(staged->device_id), "%s", v);
                } else if (!strcmp(k, "poll_interval_s")) {
                    int iv = atoi(v); if (iv < 5) iv = 5; if (iv > 300) iv = 300;
                    staged->poll_interval = iv;
                } else if (!strcmp(k, "tls_verify")) {
                    if (!strcmp(v, "on")) staged->tls_mode = 1;
                    else if (!strcmp(v, "off")) staged->tls_mode = 0;
                    else staged->tls_mode = -1;
                } else if (!strcmp(k, "ca_bundle_path")) {
                    snprintf(staged->ca_bundle_path, sizeof(staged->ca_bundle_path), "%s", v);
                }
            }
        }
        line = nl ? nl + 1 : NULL;
    }
    /* 去掉 platform_url 末尾斜杠 */
    size_t ul = strlen(staged->platform_url);
    while (ul > 0 && staged->platform_url[ul-1] == '/') staged->platform_url[--ul] = 0;
    return staged->platform_url[0] && staged->device_token[0];
}

static bool caBundleExists(FsFileSystem* sd, const char* path) {
    if (!path[0]) return false;
    FsDirEntryType t;
    return R_SUCCEEDED(fsFsGetEntryType(sd, path, &t)) && t == FsDirEntryType_File;
}

static void confSnapshot(RemoteConf* out) {
    mutexLock(&g_conf_mtx);
    *out = g_conf;
    mutexUnlock(&g_conf_mtx);
}

/* 锁内整体切换生效配置；size/mtime/hash 一并记录，供下一轮变更比对。 */
static void confApplyStaged(const RemoteConf* staged, s64 size, u64 mtime, const char* hash) {
    mutexLock(&g_conf_mtx);
    g_conf = *staged;
    g_conf_file_size = size;
    g_conf_file_mtime = mtime;
    if (hash) snprintf(g_conf_file_hash, sizeof(g_conf_file_hash), "%s", hash);
    mutexUnlock(&g_conf_mtx);
}

static void sha256Hex(const char* data, size_t len, char* hex, size_t hexsz) {
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    mbedtls_sha256_starts(&ctx, 0);
    mbedtls_sha256_update(&ctx, (const unsigned char*)data, len);
    unsigned char digest[32];
    mbedtls_sha256_finish(&ctx, digest);
    mbedtls_sha256_free(&ctx);
    for (int i = 0; i < 32 && (size_t)(i * 2 + 2) < hexsz; i++)
        snprintf(hex + i * 2, hexsz - i * 2, "%02x", digest[i]);
}

/* v46：周期（5–10s）检测 remote.conf 变更；SD 未挂载/文件缺失/读取失败/解析不全
 * 一律保留旧配置，不崩、不回退到内网裸奔。force=true 时跳过 mtime/大小预判直接比对内容哈希。 */
static bool confMaybeReload(bool force) {
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) return false;  /* SD flap：保留旧配置 */
    FsFile f;
    if (R_FAILED(fsFsOpenFile(&sd, REMOTE_CONF_PATH, FsOpenMode_Read, &f))) {
        fsFsClose(&sd);
        return false;  /* 文件缺失：保留旧配置 */
    }
    s64 sz = 0;
    bool stat_ok = R_SUCCEEDED(fsFileGetSize(&f, &sz)) && sz > 0 && sz <= 2047;
    FsTimeStampRaw ts; memset(&ts, 0, sizeof(ts));
    u64 mtime = 0;
    if (stat_ok) {
        if (R_SUCCEEDED(fsFsGetFileTimeStampRaw(&sd, REMOTE_CONF_PATH, &ts))) mtime = ts.modified;
    }

    RemoteConf live; confSnapshot(&live);
    bool unchanged = false;
    if (!force && live.platform_url[0] && stat_ok
        && sz == g_conf_file_size && mtime == g_conf_file_mtime) {
        unchanged = true;  /* 大小 + mtime 未变，跳过内容读取 */
    }

    char buf[2048]; size_t got = 0; char hash[65] = "";
    if (!unchanged && stat_ok) {
        Result rc = fsFileRead(&f, 0, buf, (u64)sz, FsReadOption_None, &got);
        if (R_SUCCEEDED(rc) && got > 0) {
            buf[got] = 0;
            sha256Hex(buf, got, hash, sizeof(hash));
            if (live.platform_url[0] && !strcmp(hash, g_conf_file_hash)) unchanged = true;
        } else {
            stat_ok = false;
        }
    }
    fsFileClose(&f);

    bool applied = false;
    if (stat_ok && !unchanged) {
        RemoteConf staged;
        if (confParseText(buf, &staged)) {
            /* TLS 校验：on 强制开启；auto 仅在 SD 上存在 CA bundle 时开启（缺 bundle 兜底不校验）。 */
            staged.tls_verify_on = (staged.tls_mode == 1) ||
                (staged.tls_mode < 0 && caBundleExists(&sd, staged.ca_bundle_path));
            confApplyStaged(&staged, sz, mtime, hash);
            applied = true;
            /* 只记版本/时间/长度/开关，不落 token 明文。 */
            logf_("remote: conf reloaded id=%s url=%s token_len=%u interval=%d tls=%s ca=%s",
                  staged.device_id, staged.platform_url, (unsigned)strlen(staged.device_token),
                  staged.poll_interval, staged.tls_verify_on ? "on" : "off", staged.ca_bundle_path);
            flushQ();
        } else {
            logf_("remote: conf parse incomplete/invalid, keep previous"); flushQ();
        }
    }
    fsFsClose(&sd);
    return applied;
}

/* 收到 401（token 失效/轮换）：标记下一轮强制重读 remote.conf，不立即重试坏身份。 */
static void confNoteUnauthorized(long http_code) {
    if (http_code == 401) g_conf_reload_req = true;
}

/* 统一设置 curl TLS 选项：校验开启时带 CA bundle（CURLOPT_CAINFO）；未开启沿用旧的
 * 不校验（内网调试/缺 bundle 兜底，见 remote.conf `tls_verify` 说明）。 */
static void applyTlsOpts(CURL* curl, const RemoteConf* c) {
    if (c->tls_verify_on) {
        curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 1L);
        curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 2L);
        if (c->ca_bundle_path[0]) curl_easy_setopt(curl, CURLOPT_CAINFO, c->ca_bundle_path);
    } else {
        curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 0L);
        curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 0L);
    }
}

/* 心跳/唤醒指令：平台在心跳响应里带 `wake:true` 或 `command` 时，立即把空闲退避周期重置回基值。 */
static void pollWakeCheck(void) {
    if (g_wake_pending) {
        g_task_interval_s = TASK_POLL_BASE;
        g_tr_interval_s = TR_POLL_BASE;
        g_wake_pending = false;
    }
}

typedef struct { char body[256]; size_t len; } HbResp;
static size_t hbWriteCb(char* ptr, size_t size, size_t nmemb, void* userdata) {
    HbResp* r = (HbResp*)userdata;
    size_t n = size * nmemb;
    if (r->len + n < sizeof(r->body)) {
        memcpy(r->body + r->len, ptr, n);
        r->len += n;
        r->body[r->len] = 0;
    }
    return n;
}

static void getPowerBrief(int* out_battery, int* out_charging) {
    *out_battery = -1;
    *out_charging = -1;
    if (R_SUCCEEDED(psmInitialize())) {
        u32 pct = 0xFFFFFFFFu;
        bool charging_enabled = false;
        psmGetBatteryChargePercentage(&pct);
        psmIsBatteryChargingEnabled(&charging_enabled);
        psmExit();
        if (pct <= 100) *out_battery = (int)pct;
        *out_charging = charging_enabled ? 1 : 0;
    }
}

static bool sendHeartbeat(CURL* curl) {
    RemoteConf c; confSnapshot(&c);
    u64 pid = 0, tid = 0;
    if (R_SUCCEEDED(pmdmntInitialize())) {
        if (R_SUCCEEDED(pmdmntGetApplicationProcessId(&pid)) && pid)
            pmdmntGetProgramId(&tid, pid);
        pmdmntExit();
    }
    sdRefreshStatus();
    u64 sd_free = g_sd_free;
    u64 up_s = (armGetSystemTick() - g_t0) / 19200000ULL;
    int battery = -1, charging = -1;
    getPowerBrief(&battery, &charging);
    char power_part[64];
    if (battery >= 0) {
        snprintf(power_part, sizeof(power_part), "\"battery\":%d,\"charging\":%d,", battery, charging < 0 ? 0 : charging);
    } else {
        snprintf(power_part, sizeof(power_part), "\"battery\":null,\"charging\":null,");
    }
    char sd_part[112];
    snprintf(sd_part, sizeof(sd_part), "\"sd\":%d,\"sd_free\":%llu,\"sd_total\":%llu,",
             (int)g_sd_mounted, (unsigned long long)g_sd_free, (unsigned long long)g_sd_total);
    char base[800];
    if (tid) {
        snprintf(base, sizeof(base),
            "{\"machine_state\":\"in_game\",\"foreground_title_id\":\"%016llx\","
            "\"storage_free\":%llu,\"uptime_s\":%llu,\"firmware\":\"v49\",%s%s"
            "\"capabilities\":[\"install\",\"remote\"]}",
            (unsigned long long)tid, (unsigned long long)sd_free, (unsigned long long)up_s, power_part, sd_part);
    } else if (g_task_busy) {
        snprintf(base, sizeof(base),
            "{\"machine_state\":\"installing\",\"storage_free\":%llu,\"uptime_s\":%llu,"
            "\"firmware\":\"v49\",%s%s\"capabilities\":[\"install\",\"remote\"]}",
            (unsigned long long)sd_free, (unsigned long long)up_s, power_part, sd_part);
    } else {
        snprintf(base, sizeof(base),
            "{\"machine_state\":\"idle\",\"storage_free\":%llu,\"uptime_s\":%llu,"
            "\"firmware\":\"v49\",%s%s\"capabilities\":[\"install\",\"remote\"]}",
            (unsigned long long)sd_free, (unsigned long long)up_s, power_part, sd_part);
    }
    /* v45：有待上报现场时，把 ≤16KiB 头部 JSON 转义后附带进心跳；缓冲走堆，不在 poll 栈放大数组。 */
    char* body = NULL;
    char* esc = NULL;
    if (g_crash_have) {
        body = (char*)malloc(40 * 1024);
        esc = (char*)malloc(CRASH_MAX_BYTES * 2 + 8);
        if (body && esc) {
            jsonEscape(g_crash_text, esc, CRASH_MAX_BYTES * 2 + 8);
            /* base 是闭合的完整 JSON 对象（末尾 '}'）：crash 字段必须插到根对象
               闭合花括号之前；拼在 '}' 之后会产生根外多余字段，平台按非法 JSON
               拒绝（400 TSB_INVALID_REQUEST「请求体须为合法 JSON」）。 */
            size_t blen = strlen(base);
            snprintf(body, 40 * 1024,
                     "%.*s,\"crash\":{\"source\":\"sysmodule_dump\",\"text\":\"%s\"}}",
                     (int)(blen - 1), base, esc);
        } else {
            /* 任一分配失败：丢弃待上报缓冲，本轮退回无 crash 的心跳（不泄漏、不发未初始化 body）。 */
            free(body); free(esc); body = NULL; esc = NULL;
        }
    }
    free(esc);
    if (!body) body = base;
    char url[256];
    snprintf(url, sizeof(url), "%s/api/devices/me/heartbeat", c.platform_url);
    char hdr_token[220];
    snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", c.device_token);
    struct curl_slist* headers = NULL;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    headers = curl_slist_append(headers, hdr_token);
    HbResp resp; memset(&resp, 0, sizeof(resp));
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_POST, 1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)strlen(body));
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, hbWriteCb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &resp);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 8L);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 5L);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    applyTlsOpts(curl, &c);
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
    CURLcode rc = curl_easy_perform(curl);
    long code = 0; curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
    g_hb_code = (u32)code;
    confNoteUnauthorized(code);
    bool ok = (rc == CURLE_OK && code == 200);
    if (ok) {
        /* 平台在心跳响应里带唤醒/指令时重置空闲退避周期 */
        if (strstr(resp.body, "\"wake\":true") || strstr(resp.body, "\"command\"")) g_wake_pending = true;
        /* 崩溃现场已送达：写 SD 标记去重并清待上报；网络失败则保留，下轮重试。 */
        if (g_crash_have) { crashSaveMark(g_crash_name); g_crash_have = false; g_crash_text[0] = 0; }
        g_hb_ok++;
    }
    else {
        g_hb_err++;
        logf_("remote: hb fail rc=%d http=%ld resp=%.80s", (int)rc, code, resp.body); flushQ();
    }
    curl_slist_free_all(headers);
    if (body != base) free(body);
    /* 重置 POST 选项，避免下次沿用失效指针 */
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    return ok;
}

static void pollThread(void* arg) {
    (void)arg;
    svcSleepThread(5ULL * 1000000000ULL);
    /* v46：启动先读一份配置；缺失/不全不退出，后续周期重载仍可能捡到后补的 remote.conf。 */
    confMaybeReload(true);
    RemoteConf boot; confSnapshot(&boot);
    if (!boot.platform_url[0] || !boot.device_token[0]) {
        logf_("remote: 无 remote.conf 或缺少 platform_url/token，保持内网模式");
        flushQ();
    } else {
        logf_("remote: conf ok device_id=%s url=%s token_len=%u interval=%d tls=%s ca=%s",
              boot.device_id, boot.platform_url, (unsigned)strlen(boot.device_token),
              boot.poll_interval, boot.tls_verify_on ? "on" : "off", boot.ca_bundle_path);
        flushQ();
    }
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) { logf_("remote: curl_global_init failed"); flushQ(); return; }
    CURL* curl = curl_easy_init();
    if (!curl) { logf_("remote: curl_easy_init failed"); flushQ(); return; }
    while (true) {
        /* v46：401 标记 / 周期检测配置变更；解析失败或 SD flap 时保留旧配置。 */
        bool force = g_conf_reload_req;
        g_conf_reload_req = false;
        confMaybeReload(force);
        RemoteConf c; confSnapshot(&c);
        if (!c.platform_url[0] || !c.device_token[0]) {
            svcSleepThread(5ULL * 1000000000ULL);
            continue;
        }
        /* v45：本轮心跳前检查有无未上报的本 PID 崩溃现场；已有待上报则保留、不重复扫描。 */
        if (!g_crash_have) crashScanNext();
        bool ok = sendHeartbeat(curl);
        if (ok && ((g_hb_ok % 8) == 1 || g_hb_ok <= 2)) {
            logf_("remote: hb ok #%u state=%s code=%u", (unsigned)g_hb_ok,
                  g_hb_code == 200 ? "posted" : "?", (unsigned)g_hb_code);
            flushQ();
        }
        /* 失败后 3 秒快速重试；成功按配置周期。睡眠切成 5s 片，片间重读配置，保证 5–10s 内生效。 */
        u64 period = ok ? (u64)c.poll_interval : 3;
        u64 slept = 0;
        while (slept < period) {
            u64 step = period - slept < 5 ? period - slept : 5;
            svcSleepThread(step * 1000000000ULL);
            slept += step;
            bool f2 = g_conf_reload_req;
            g_conf_reload_req = false;
            confMaybeReload(f2);
        }
    }
}

/* ---------------- v34：平台任务拉取 -> 本机 8099 执行 -> 回写结果 ---------------- */

static void jsonEscape(const char* in, char* out, size_t outsz) {
    size_t j = 0;
    for (const unsigned char* p = (const unsigned char*)in; *p && j + 7 < outsz; p++) {
        unsigned char ch = *p;
        if (ch == '"' || ch == '\\') { out[j++] = '\\'; out[j++] = (char)ch; }
        else if (ch == '\n') { out[j++] = '\\'; out[j++] = 'n'; }
        else if (ch == '\r') { out[j++] = '\\'; out[j++] = 'r'; }
        else if (ch == '\t') { out[j++] = '\\'; out[j++] = 't'; }
        else if (ch < 0x20) { j += (size_t)snprintf(out + j, outsz - j, "\\u%04x", ch); }
        else out[j++] = (char)ch;
    }
    out[j] = 0;
}

static bool jsonParseString(const char* p, char* out, size_t outsz) {
    /* p 指向字段名的结束引号之后 */
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    if (*p != '"') return false;
    p++;
    size_t j = 0;
    while (*p && *p != '"' && j + 1 < outsz) {
        if (*p == '\\' && p[1]) {
            p++;
            if (*p == 'n') out[j++] = '\n';
            else if (*p == 'r') out[j++] = '\r';
            else if (*p == 't') out[j++] = '\t';
            else out[j++] = *p;
            p++;
        } else out[j++] = *p++;
    }
    out[j] = 0;
    return true;
}

static bool taskRespOk(const char* resp) {
    if (!resp[0]) return false;
    if (!strncmp(resp, "ERR", 3)) return false;
    if (strstr(resp, "BUSY")) return false;
    const char* p = strstr(resp, "install rc=");
    if (p) {
        int rc = atoi(p + 11);
        if (rc != 0) return false;
    }
    p = strstr(resp, "APP DEL ");
    if (p) {
        const char* mp = strstr(p, "metas=");
        if (mp) {
            int metas = atoi(mp + 6);
            if (metas <= 0) return false;
        }
    }
    p = resp;
    while ((p = strstr(p, " rc=0x")) != NULL) {
        unsigned long rc = strtoul(p + 6, NULL, 16);
        if (rc != 0) return false;
        p += 6;
    }
    return true;
}

/* v41：平台任务在进程内执行，不再经回环 8099 TCP。
 * 旧版 taskThread → localExec 回环连本机 8099 → worker 跑命令；网络掉线瞬间
 * 本机回环连接被协议栈拆掉/复位时，localExec 读到 0 字节即回 `ERR no response`，
 * 而 worker 仍在后台下载（D27 证据：cdl 29% 之后才出 no response），任务被提前
 * 置 failed。改为任务 worker 串行跑命令、回包写内存缓冲：任务线程等待真实命令
 * 结果再回写，命令通道抖动不会误报。 */
static int runTaskLocal(const char* cmd, char* resp, size_t respsz) {
    g_disp_sink[0] = 0; g_disp_sink_len = 0; g_disp_capture = 1;
    dispatch(-1, cmd);
    g_disp_capture = 0;
    snprintf(resp, respsz, "%s", g_disp_sink);
    return resp[0] ? 0 : -1;
}

static size_t capWriteCb(char* ptr, size_t size, size_t nmemb, void* userdata) {
    HbResp* r = (HbResp*)userdata;
    size_t n = size * nmemb;
    if (r->len + n < sizeof(r->body)) {
        memcpy(r->body + r->len, ptr, n);
        r->len += n;
        r->body[r->len] = 0;
    }
    return n;
}

typedef struct { char* data; size_t len; size_t cap; } BigResp;
static size_t bigWriteCb(char* ptr, size_t size, size_t nmemb, void* userdata) {
    BigResp* r = (BigResp*)userdata;
    size_t n = size * nmemb;
    if (r->len + n + 1 > r->cap) {
        size_t ncap = r->cap ? r->cap * 2 : 4096;
        while (ncap < r->len + n + 1) ncap *= 2;
        char* nb = (char*)realloc(r->data, ncap);
        if (!nb) return 0;
        r->data = nb; r->cap = ncap;
    }
    memcpy(r->data + r->len, ptr, n);
    r->len += n;
    r->data[r->len] = 0;
    return n;
}

/* v49（L1）：真实拾取锚点需要的 epoch 秒。timeInitialize 已在 main 里成功（rc_time 记日志），
 * 这里只做 IPC 取值；取不到（服务异常/时间未校时）返回 -1，回包不带 picked_at，
 * 平台侧据此回退 updated_at 代理锚点——宁可不报，也不报假锚点。 */
static s64 taskEpochNow(void) {
    u64 t = 0;
    if (R_SUCCEEDED(timeGetCurrentTime(TimeType_UserSystemClock, &t)) && t > 1600000000ULL)
        return (s64)t;
    return -1;
}

/* v49：任务回包体（纯函数，便于宿主 C 边界单测，不触碰网络/全局状态）。
 * picked_at>0 才带 picked_at（取走任务的设备 epoch 秒）；poll_gap>=0 才带 poll_gap
 * （上次取任务回包→本次取走的秒数）；device_now>0 才带 device_now（回包发出时的设备 epoch 秒）。
 * 三个键都是新增顶层键，旧平台 payload.get 取不到即按 None 处理，行为不变。
 * device_now 用于平台侧校准设备与平台时钟偏差（Switch RTC 可能与服务器差十几秒）：
 * 平台按 offset=收到回包时刻−device_now 把 picked_at 折算到平台时基再落库。
 * 返回写入长度；缓冲不足返回 -1（调用方按发送失败处理，绝不截断 JSON）。 */
static int taskReportBody(char* out, size_t outsz, bool ok, const char* esc_msg,
                          long long picked_at, long long poll_gap, long long device_now) {
    const char* st = ok ? "done" : "failed";
    int rc = ok ? 0 : 1;
    int n;
    if (picked_at > 0 && poll_gap >= 0 && device_now > 0)
        n = snprintf(out, outsz,
                     "{\"state\":\"%s\",\"result_code\":%d,\"result_msg\":\"%s\","
                     "\"picked_at\":%lld,\"poll_gap\":%lld,\"device_now\":%lld}",
                     st, rc, esc_msg, picked_at, poll_gap, device_now);
    else if (picked_at > 0 && device_now > 0)
        n = snprintf(out, outsz,
                     "{\"state\":\"%s\",\"result_code\":%d,\"result_msg\":\"%s\","
                     "\"picked_at\":%lld,\"device_now\":%lld}",
                     st, rc, esc_msg, picked_at, device_now);
    else if (picked_at > 0)
        n = snprintf(out, outsz,
                     "{\"state\":\"%s\",\"result_code\":%d,\"result_msg\":\"%s\","
                     "\"picked_at\":%lld}",
                     st, rc, esc_msg, picked_at);
    else
        n = snprintf(out, outsz, "{\"state\":\"%s\",\"result_code\":%d,\"result_msg\":\"%s\"}",
                     st, rc, esc_msg);
    if (n < 0 || (size_t)n >= outsz) return -1;
    return n;
}

static bool taskReport(CURL* curl, int id, bool ok, const char* msg) {
    RemoteConf c; confSnapshot(&c);
    char url[256];
    snprintf(url, sizeof(url), "%s/api/devices/me/tasks/%d/report", c.platform_url, id);
    char hdr_token[220];
    snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", c.device_token);
    size_t need = strlen(msg) * 2 + 256;
    char* body = (char*)malloc(need);
    if (!body) return false;
    char* esc = (char*)malloc(strlen(msg) * 2 + 8);
    if (!esc) { free(body); return false; }
    jsonEscape(msg, esc, strlen(msg) * 2 + 8);
    /* v49：带上真实拾取锚点（无则不带，旧平台忽略未知字段）。 */
    int blen = taskReportBody(body, need, ok, esc, (long long)g_task_picked_at,
                              (long long)g_task_poll_gap, (long long)taskEpochNow());
    free(esc);
    if (blen < 0) { free(body); return false; }
    struct curl_slist* headers = NULL;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    headers = curl_slist_append(headers, hdr_token);
    HbResp resp; memset(&resp, 0, sizeof(resp));
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_POST, 1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)blen);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, capWriteCb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &resp);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 20L);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 8L);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    applyTlsOpts(curl, &c);
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
    CURLcode rc = curl_easy_perform(curl);
    long code = 0; curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
    confNoteUnauthorized(code);
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    curl_slist_free_all(headers);
    free(body);
    bool rok = (rc == CURLE_OK && code == 200);
    if (rok) {
        g_task_rep++;
        logf_("task: report #%d ok state=%s http=%ld picked_at=%lld poll_gap=%lld", id,
              ok ? "done" : "failed", code, (long long)g_task_picked_at, (long long)g_task_poll_gap);
        /* 本次锚点已落平台，清掉避免下一次回包复用旧锚点 */
        g_task_picked_at = -1;
        g_task_poll_gap = -1;
    }
    else { g_task_err++; logf_("task: report #%d fail rc=%d http=%ld resp=%.80s", id, (int)rc, code, resp.body); }
    flushQ();
    return rok;
}

static bool taskFetch(CURL* curl, char** out_body) {
    RemoteConf c; confSnapshot(&c);
    /* v48：任务通道带长轮询 wait；旧平台不认该参数时按立即返回处理，向后兼容。 */
    char url[272];
    snprintf(url, sizeof(url), "%s/api/devices/me/tasks?wait=%u", c.platform_url, TASK_LONGPOLL_WAIT);
    char hdr_token[220];
    snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", c.device_token);
    struct curl_slist* headers = NULL;
    headers = curl_slist_append(headers, hdr_token);
    BigResp br; memset(&br, 0, sizeof(br));
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, bigWriteCb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &br);
    /* 总时长须超过长轮询 wait(18s)，留服务端超时/网络余量；连接超时保持 8s。 */
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 25L);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 8L);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    applyTlsOpts(curl, &c);
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
    CURLcode rc = curl_easy_perform(curl);
    long code = 0; curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
    confNoteUnauthorized(code);
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    curl_slist_free_all(headers);
    g_task_polls++;
    if (rc != CURLE_OK || code != 200) {
        g_task_err++;
        if ((g_task_err % 8) == 1) {
            logf_("task: fetch fail rc=%d http=%ld resp=%.80s", (int)rc, code, br.data ? br.data : "");
            flushQ();
        }
        free(br.data);
        return false;
    }
    if (!br.data) { br.data = (char*)calloc(1, 1); }
    *out_body = br.data;
    return true;
}

/* v48：任务通道下一轮间隔（纯函数，便于宿主 C 边界单测，不触碰网络/状态）。
 * busy=上一轮执行过任务；activity=上一轮有待重试回写；prev=当前空闲间隔（秒）。
 * 返回下次睡眠秒数：忙时 0（回包后立即连拉）；有活动回基值；空闲翻倍到上限。 */
static u32 taskNextInterval(bool busy, bool activity, u32 prev) {
    if (busy) return 0;
    if (activity) return TASK_POLL_BASE;
    u32 next = prev * 2;
    if (next > TASK_POLL_CAP || prev >= TASK_POLL_CAP) next = TASK_POLL_CAP;
    return next;
}

static void taskThread(void* arg) {
    (void)arg;
    /* 等 pollThread 初始化 curl global、tcpThread 起 8099 监听 */
    svcSleepThread(8ULL * 1000000000ULL);
    CURL* curl = curl_easy_init();
    if (!curl) { logf_("task: curl init failed"); flushQ(); return; }
    logf_("task: thread start poll=%ds", TASK_POLL_BASE);
    flushQ();
    while (true) {
        RemoteConf c; confSnapshot(&c);
        if (!c.platform_url[0] || !c.device_token[0]) {
            /* v46：配置后补/热重载未就绪时挂起等待，不退出线程（旧版直接退出）。 */
            svcSleepThread(5ULL * 1000000000ULL);
            continue;
        }
        pollWakeCheck();
        bool activity = false;
        /* 1) 先重试上次未成功的回写，避免重复执行设备动作 */
        if (g_rep_pending_id > 0) {
            activity = true;
            if (taskReport(curl, g_rep_pending_id, g_rep_pending_ok != 0, g_task_resp)) {
                g_rep_pending_id = 0;
                if (g_task_resp[0] && (strstr(g_task_resp, "REBOOTING") || strstr(g_task_resp, "SHUTTING DOWN"))) {
                    /* 设备马上重启/关机，等系统切换 */
                    svcSleepThread(10ULL * 1000000000ULL);
                }
            } else {
                g_task_interval_s = TASK_POLL_BASE;
                svcSleepThread(3ULL * 1000000000ULL);
                continue;
            }
        }
        char* body = NULL;
        bool had_task = false;
        if (taskFetch(curl, &body)) {
            s64 fetched_at = taskEpochNow();
            const char* p = body;
            /* 服务端对象字段顺序：id ... params(object) ... command ...；不能从 command
             * 往前找最近的 '{'（会落进 params 的子对象导致取不到 id），改为按 id 顺序扫描。 */
            while ((p = strstr(p, "\"id\"")) != NULL) {
                const char* idp = p;
                p += 4;
                const char* cp = strchr(idp, ':');
                int id = cp ? atoi(cp + 1) : 0;
                const char* next = strstr(p, "\"id\"");
                const char* ck = strstr(p, "\"command\"");
                if (id <= 0 || !ck || (next && ck > next)) continue;
                char cmd[900];
                cmd[0] = 0;
                jsonParseString(ck + 9, cmd, sizeof(cmd));
                if (!cmd[0]) continue;
                had_task = true;
                /* v49（L1）：任务真正取走的一刻 = 拾取锚点，先于命令执行，不含执行耗时。 */
                {
                    s64 picked = taskEpochNow();
                    s64 gap = -1;
                    if (picked > 0 && g_task_prev_fetch_at > 0 && picked >= g_task_prev_fetch_at)
                        gap = picked - g_task_prev_fetch_at;
                    g_task_picked_at = picked;
                    g_task_poll_gap = gap;
                    logf_("task: picked #%d at=%lld gap=%lld", id, (long long)picked, (long long)gap);
                }
                /* 与待重试回写相比避免刚执行过又拿到旧列表（理论上回写成功后不会再返回） */
                g_task_busy = 1;
                snprintf(g_task_last, sizeof(g_task_last), "%s", cmd);
                logf_("task: exec #%d %s", id, cmd); flushQ();
                g_task_resp[0] = 0;
                runTaskLocal(cmd, g_task_resp, sizeof(g_task_resp));
                bool ok = taskRespOk(g_task_resp);
                if (ok) g_task_ok++; else g_task_err++;
                logf_("task: #%d ok=%d resp=%.160s", id, (int)ok, g_task_resp); flushQ();
                /* 回写完成前保持 busy，避免心跳在安装收尾时误报空闲 */
                if (!taskReport(curl, id, ok, g_task_resp)) {
                    g_rep_pending_id = id;
                    g_rep_pending_ok = ok ? 1 : 0;
                    g_task_busy = 0;
                    break;
                }
                g_task_busy = 0;
                if (strstr(g_task_resp, "REBOOTING") || strstr(g_task_resp, "SHUTTING DOWN")) {
                    svcSleepThread(10ULL * 1000000000ULL);
                }
            }
            /* v49：本轮回包时刻作为下一次 poll_gap 的起点（拉取结束，不含任务执行）。 */
            if (fetched_at > 0) g_task_prev_fetch_at = fetched_at;
            free(body);
        } else {
            /* 网络/平台失败：回到基值快速重试，不在故障期叠加空闲退避 */
            g_task_interval_s = TASK_POLL_BASE;
            svcSleepThread(3ULL * 1000000000ULL);
            continue;
        }
        /* v48：忙时回包后立即连拉（不睡眠）；有待重试回写回基值；空闲翻倍到上限。 */
        u32 next = taskNextInterval(had_task, activity, g_task_interval_s);
        if (had_task) g_task_interval_s = TASK_POLL_BASE;
        else g_task_interval_s = next;
        if (next > 0) svcSleepThread((u64)next * 1000000000ULL);
    }
}

/* ---------------- v37：平台文件传输（分片/续传/临时文件原子替换） ---------------- */

#define TR_CHUNK_SIZE (256 * 1024)

typedef struct {
    int id;
    char direction[16];
    char device_path[260];
    char file_name[128];
    long long size;
    char sha256[65];
} TrTask;

static bool jsonParseInt(const char* p, long long* out) {
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    if (*p != ':') return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    char* end = NULL;
    long long v = strtoll(p, &end, 10);
    if (end == p) return false;
    *out = v;
    return true;
}

static bool trParseOne(const char* begin, const char* end, TrTask* t) {
    memset(t, 0, sizeof(*t));
    const char* p = strstr(begin, "\"id\"");
    if (!p || p >= end) return false;
    long long id = 0;
    if (!jsonParseInt(p + 4, &id)) return false;
    t->id = (int)id;
    p = strstr(begin, "\"direction\"");
    if (p && p < end) jsonParseString(p + 11, t->direction, sizeof(t->direction));
    p = strstr(begin, "\"device_path\"");
    if (p && p < end) jsonParseString(p + 13, t->device_path, sizeof(t->device_path));
    p = strstr(begin, "\"file_name\"");
    if (p && p < end) jsonParseString(p + 11, t->file_name, sizeof(t->file_name));
    p = strstr(begin, "\"size\"");
    if (p && p < end) jsonParseInt(p + 6, &t->size);
    p = strstr(begin, "\"sha256\"");
    if (p && p < end) jsonParseString(p + 9, t->sha256, sizeof(t->sha256));
    return t->id > 0;
}

static void trRemoveFile(FsFileSystem* sd, const char* path) {
    FsDirEntryType t;
    if (R_SUCCEEDED(fsFsGetEntryType(sd, path, &t)) && t == FsDirEntryType_File)
        fsFsDeleteFile(sd, path);
}

static bool trFileSize(FsFileSystem* sd, const char* path, s64* out) {
    FsFile f;
    if (R_FAILED(fsFsOpenFile(sd, path, FsOpenMode_Read, &f))) { *out = -1; return false; }
    s64 sz = 0;
    Result rc = fsFileGetSize(&f, &sz);
    fsFileClose(&f);
    if (R_FAILED(rc)) { *out = -1; return false; }
    *out = sz;
    return true;
}

static bool trSha256File(FsFileSystem* sd, const char* path, char* hex, size_t hexsz) {
    FsFile f;
    if (R_FAILED(fsFsOpenFile(sd, path, FsOpenMode_Read, &f))) return false;
    s64 sz = 0;
    if (R_FAILED(fsFileGetSize(&f, &sz))) { fsFileClose(&f); return false; }
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    mbedtls_sha256_starts(&ctx, 0);
    unsigned char buf[65536];
    s64 off = 0;
    bool ok = true;
    while (off < sz) {
        size_t got = 0;
        u32 want = (u32)sizeof(buf);
        if (sz - off < (s64)want) want = (u32)(sz - off);
        Result rc = fsFileRead(&f, off, buf, want, FsReadOption_None, &got);
        if (R_FAILED(rc) || got == 0) { ok = false; break; }
        mbedtls_sha256_update(&ctx, buf, got);
        off += (s64)got;
    }
    unsigned char digest[32];
    mbedtls_sha256_finish(&ctx, digest);
    mbedtls_sha256_free(&ctx);
    fsFileClose(&f);
    if (!ok) return false;
    for (int i = 0; i < 32 && (size_t)(i * 2 + 2) < hexsz; i++)
        snprintf(hex + i * 2, hexsz - i * 2, "%02x", digest[i]);
    return true;
}

/* 平台→设备：下载到 <target>.tsbtmp，校验大小/哈希后原子替换；失败不留临时文件。 */
static bool trDownloadFile(CURL* curl, int id, const char* target, const char* expect_sha,
                           long long expect_size, char* msg, size_t msgl) {
    (void)curl;
    RemoteConf c; confSnapshot(&c);
    if (!sdReadyForWrite((s64)expect_size, msg, msgl)) return false;
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { snprintf(msg, msgl, "sd open fail"); return false; }
    char temp[270];
    snprintf(temp, sizeof(temp), "%s.tsbtmp", target);

    s64 have = 0;
    trFileSize(&sd, temp, &have);
    if (have < 0) have = 0;

    char url[300];
    snprintf(url, sizeof(url), "%s/api/devices/me/transfers/%d/file", c.platform_url, id);

    char dlmsg[160];
    bool ok = httpDownload(url, temp, (s64)have, c.device_token, dlmsg, sizeof(dlmsg));
    if (!ok) {
        snprintf(msg, msgl, "下载失败: %.80s", dlmsg);
        trRemoveFile(&sd, temp); fsFsClose(&sd); return false;
    }

    s64 final_size = 0;
    if (!trFileSize(&sd, temp, &final_size) || final_size <= 0) {
        snprintf(msg, msgl, "临时文件缺失"); trRemoveFile(&sd, temp); fsFsClose(&sd); return false;
    }
    if (expect_size > 0 && final_size != expect_size) {
        snprintf(msg, msgl, "大小不一致 本地=%lld 期望=%lld", (long long)final_size, (long long)expect_size);
        trRemoveFile(&sd, temp); fsFsClose(&sd); return false;
    }
    if (expect_sha[0]) {
        char actual_sha[65] = "";
        if (!trSha256File(&sd, temp, actual_sha, sizeof(actual_sha))) {
            snprintf(msg, msgl, "哈希计算失败"); trRemoveFile(&sd, temp); fsFsClose(&sd); return false;
        }
        if (strcmp(actual_sha, expect_sha) != 0) {
            snprintf(msg, msgl, "SHA-256 不一致");
            trRemoveFile(&sd, temp); fsFsClose(&sd); return false;
        }
    }
    /* 校验通过后原子替换：SD 卡 rename 不覆盖已存在文件，先删旧目标再改名。 */
    FsDirEntryType t;
    if (R_SUCCEEDED(fsFsGetEntryType(&sd, target, &t))) fsFsDeleteFile(&sd, target);
    Result rc = fsFsRenameFile(&sd, temp, target);
    if (R_FAILED(rc)) {
        snprintf(msg, msgl, "改名 0x%08x", (unsigned)rc);
        trRemoveFile(&sd, temp); fsFsClose(&sd); return false;
    }
    snprintf(msg, msgl, "ok %lld B", (long long)final_size);
    fsFsClose(&sd);
    return true;
}

/* 设备→平台：分块 POST 到 /upload?offset=，409 按平台期望偏移回退重试。 */
static bool trUploadFile(CURL* curl, int id, const char* local_path, char* out_sha, size_t shasz,
                         s64* out_size, char* msg, size_t msgl) {
    RemoteConf c; confSnapshot(&c);
    if (!sdReadyForWrite(0, msg, msgl)) return false;
    FsFileSystem sd;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { snprintf(msg, msgl, "sd open fail"); return false; }
    s64 total = 0;
    if (!trFileSize(&sd, local_path, &total) || total <= 0) {
        snprintf(msg, msgl, "本地文件不存在或为空"); fsFsClose(&sd); return false;
    }
    FsFile f;
    if (R_FAILED(fsFsOpenFile(&sd, local_path, FsOpenMode_Read, &f))) {
        snprintf(msg, msgl, "本地文件打开失败"); fsFsClose(&sd); return false;
    }
    char* buf = (char*)malloc(TR_CHUNK_SIZE);
    if (!buf) { fsFileClose(&f); fsFsClose(&sd); snprintf(msg, msgl, "nomem"); return false; }

    s64 offset = 0;
    int attempts = 0;
    bool ok = false;
    while (offset < total && attempts < 4) {
        u32 want = TR_CHUNK_SIZE;
        if (total - offset < (s64)want) want = (u32)(total - offset);
        size_t got = 0;
        Result rc = fsFileRead(&f, offset, buf, want, FsReadOption_None, &got);
        if (R_FAILED(rc) || got == 0) {
            snprintf(msg, msgl, "读文件 0x%08x @%lld", (unsigned)rc, (long long)offset); break;
        }
        char url[300];
        snprintf(url, sizeof(url), "%s/api/devices/me/transfers/%d/upload?offset=%lld",
                 c.platform_url, id, (long long)offset);
        char hdr_token[220];
        snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", c.device_token);
        struct curl_slist* headers = NULL;
        headers = curl_slist_append(headers, "Content-Type: application/octet-stream");
        headers = curl_slist_append(headers, hdr_token);
        HbResp resp; memset(&resp, 0, sizeof(resp));
        curl_easy_setopt(curl, CURLOPT_URL, url);
        curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
        curl_easy_setopt(curl, CURLOPT_POST, 1L);
        curl_easy_setopt(curl, CURLOPT_POSTFIELDS, buf);
        curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)got);
        curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, capWriteCb);
        curl_easy_setopt(curl, CURLOPT_WRITEDATA, &resp);
        curl_easy_setopt(curl, CURLOPT_TIMEOUT, 30L);
        curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 8L);
        curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
        applyTlsOpts(curl, &c);
        curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
        curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
        CURLcode crc = curl_easy_perform(curl);
        long code = 0; curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
        confNoteUnauthorized(code);
        curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
        curl_slist_free_all(headers);

        if (crc == CURLE_OK && code == 200) {
            offset += (s64)got;
            attempts = 0;
        } else if (code == 409) {
            long long expect = 0;
            const char* p = strstr(resp.body, "\"progress\"");
            if (p && jsonParseInt(p + 10, &expect) && expect >= 0 && expect < total) offset = expect;
            attempts++;
            svcSleepThread(1000000000ULL);
        } else {
            snprintf(msg, msgl, "上传 http=%ld rc=%d", code, (int)crc);
            attempts++;
            svcSleepThread(1000000000ULL);
        }
    }
    if (offset >= total) {
        if (!trSha256File(&sd, local_path, out_sha, shasz)) out_sha[0] = 0;
        *out_size = total;
        ok = true;
    } else {
        snprintf(msg, msgl, "上传未完成 @%lld/%lld", (long long)offset, (long long)total);
    }
    free(buf); fsFileClose(&f); fsFsClose(&sd);
    return ok;
}

static bool trReport(CURL* curl, const TrTask* t, bool ok, const char* sha256, s64 size, const char* msg) {
    RemoteConf c; confSnapshot(&c);
    char url[300];
    snprintf(url, sizeof(url), "%s/api/devices/me/transfers/%d/report", c.platform_url, t->id);
    char hdr_token[220];
    snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", c.device_token);
    char* esc = (char*)malloc(strlen(msg) * 2 + 8);
    if (!esc) return false;
    jsonEscape(msg, esc, strlen(msg) * 2 + 8);
    char body[600];
    snprintf(body, sizeof(body),
        "{\"state\":\"%s\",\"progress\":%lld,\"size\":%lld,\"sha256\":\"%s\",\"result_msg\":\"%s\"}",
        ok ? "done" : "failed", (long long)size, (long long)size, sha256, esc);
    free(esc);
    struct curl_slist* headers = NULL;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    headers = curl_slist_append(headers, hdr_token);
    HbResp resp; memset(&resp, 0, sizeof(resp));
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_POST, 1L);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body);
    curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE, (long)strlen(body));
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, capWriteCb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &resp);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 20L);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 8L);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    applyTlsOpts(curl, &c);
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
    CURLcode rc = curl_easy_perform(curl);
    long code = 0; curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
    confNoteUnauthorized(code);
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    curl_slist_free_all(headers);
    bool rok = (rc == CURLE_OK && code == 200);
    if (rok) g_tr_ok++; else g_tr_err++;
    logf_("tr: report #%d ok=%d http=%ld", t->id, (int)rok, code); flushQ();
    return rok;
}

static bool trFetch(CURL* curl, char** out_body) {
    RemoteConf c; confSnapshot(&c);
    char url[280];
    snprintf(url, sizeof(url), "%s/api/devices/me/transfers", c.platform_url);
    char hdr_token[220];
    snprintf(hdr_token, sizeof(hdr_token), "X-Device-Token: %s", c.device_token);
    struct curl_slist* headers = NULL;
    headers = curl_slist_append(headers, hdr_token);
    BigResp br; memset(&br, 0, sizeof(br));
    curl_easy_setopt(curl, CURLOPT_URL, url);
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, bigWriteCb);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &br);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 12L);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, 8L);
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    applyTlsOpts(curl, &c);
    curl_easy_setopt(curl, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(curl, CURLOPT_USERAGENT, "tseed-sys/v49");
    CURLcode rc = curl_easy_perform(curl);
    long code = 0; curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &code);
    confNoteUnauthorized(code);
    curl_easy_setopt(curl, CURLOPT_HTTPGET, 1L);
    curl_slist_free_all(headers);
    if (rc != CURLE_OK || code != 200) { free(br.data); return false; }
    if (!br.data) br.data = (char*)calloc(1, 1);
    *out_body = br.data;
    return true;
}

static void transferThread(void* arg) {
    (void)arg;
    svcSleepThread(10ULL * 1000000000ULL);
    CURL* curl = curl_easy_init();
    if (!curl) { logf_("tr: curl init failed"); flushQ(); return; }
    logf_("tr: thread start"); flushQ();
    while (true) {
        RemoteConf c; confSnapshot(&c);
        if (!c.platform_url[0] || !c.device_token[0]) {
            /* v46：配置未就绪时挂起等待，不退出线程（旧版直接退出）。 */
            svcSleepThread(5ULL * 1000000000ULL);
            continue;
        }
        pollWakeCheck();
        char* body = NULL;
        bool had_task = false;
        if (trFetch(curl, &body)) {
            const char* p = body;
            while ((p = strstr(p, "\"id\"")) != NULL) {
                const char* next = strstr(p + 4, "\"id\"");
                TrTask t;
                if (trParseOne(p, next ? next : body + strlen(body), &t)) {
                    g_tr_busy = 1;
                    had_task = true;
                    char msg[256]; msg[0] = 0;
                    bool ok = false;
                    char sha[65] = ""; s64 size = 0;
                    if (!strcmp(t.direction, "upload")) {
                        ok = trUploadFile(curl, t.id, t.device_path, sha, sizeof(sha), &size, msg, sizeof(msg));
                    } else if (!strcmp(t.direction, "download")) {
                        ok = trDownloadFile(curl, t.id, t.device_path, t.sha256, t.size, msg, sizeof(msg));
                        if (ok) size = t.size;
                    } else {
                        snprintf(msg, sizeof(msg), "未知方向 %s", t.direction);
                    }
                    trReport(curl, &t, ok, sha, size, msg);
                    g_tr_busy = 0;
                }
                p = next ? next : body + strlen(body);
            }
            free(body);
        } else {
            g_tr_interval_s = TR_POLL_BASE;
            svcSleepThread(3ULL * 1000000000ULL);
            continue;
        }
        if (had_task) g_tr_interval_s = TR_POLL_BASE;
        else if (g_tr_interval_s < TR_POLL_CAP)
            g_tr_interval_s = (g_tr_interval_s * 2 > TR_POLL_CAP) ? TR_POLL_CAP : g_tr_interval_s * 2;
        svcSleepThread((u64)g_tr_interval_s * 1000000000ULL);
    }
}

static void netHeal(void) {
    g_reopen++;
    if (g_sock >= 0) { close(g_sock); g_sock = -1; }
    g_sock = socket(AF_INET, SOCK_DGRAM, 0);
    if (g_sock < 0) { socketExit(); socketInitializeDefault(); g_sock = socket(AF_INET, SOCK_DGRAM, 0); }
    logf_("netHeal #%u socket=%d peer=%s", g_reopen, g_sock, g_peer_ip);
    flushQ();
}

int main(int argc, char** argv) {
    (void)argc; (void)argv;
    g_t0 = armGetSystemTick();
    mutexInit(&g_mtx); mutexInit(&g_qmtx);
    setPeer("192.168.2.1");
    Result rc_sm = smInitialize();
    Result rc_fs = fsInitialize();
    Result rc_nifm = nifmInitialize(NifmServiceType_System);
    Result rc_bsd = 1;
    for (int i = 0; i < 90; i++) {
        rc_bsd = socketInitializeDefault();
        if (R_SUCCEEDED(rc_bsd)) { g_sock = socket(AF_INET, SOCK_DGRAM, 0); if (g_sock >= 0) break; }
        svcSleepThread(2000000000ULL);
    }
    Result rc_ncm = ncmInitialize();
    Result rc_time = timeInitialize();
    curl_global_init(CURL_GLOBAL_DEFAULT);
    logf_("==== tseed-sys v49 boot ====");
    logf_("sm=0x%08x fs=0x%08x nifm=0x%08x bsd=0x%08x sock=%d peer=%s", rc_sm, rc_fs, rc_nifm, rc_bsd, g_sock, g_peer_ip);
    logf_("ncm=0x%08x time=0x%08x", rc_ncm, rc_time);
    flushQ();

    Thread tw, tt, tk, tp, tq;
    if (R_SUCCEEDED(threadCreate(&tw, writerThread, NULL, g_stack_writer, sizeof(g_stack_writer), 0x2C, -2)) && R_SUCCEEDED(threadStart(&tw)))
        logf_("writer thread ok"); else logf_("writer thread FAILED");
    if (R_SUCCEEDED(threadCreate(&tk, workerThread, NULL, g_stack_worker, sizeof(g_stack_worker), 0x2C, -2)) && R_SUCCEEDED(threadStart(&tk)))
        logf_("worker thread ok"); else logf_("worker thread FAILED");
    if (R_SUCCEEDED(threadCreate(&tt, tcpThread, NULL, g_stack_tcp, sizeof(g_stack_tcp), 0x2C, -2)) && R_SUCCEEDED(threadStart(&tt)))
        logf_("tcp thread ok"); else logf_("tcp thread FAILED");
    if (R_SUCCEEDED(threadCreate(&tp, pollThread, NULL, g_stack_poll, sizeof(g_stack_poll), 0x2C, -2)) && R_SUCCEEDED(threadStart(&tp)))
        logf_("poll thread ok"); else logf_("poll thread FAILED");
    if (R_SUCCEEDED(threadCreate(&tq, taskThread, NULL, g_stack_tasks, sizeof(g_stack_tasks), 0x2C, -2)) && R_SUCCEEDED(threadStart(&tq)))
        logf_("task thread ok"); else logf_("task thread FAILED");
    Thread ttr;
    if (R_SUCCEEDED(threadCreate(&ttr, transferThread, NULL, g_stack_tr, sizeof(g_stack_tr), 0x2C, -2)) && R_SUCCEEDED(threadStart(&ttr)))
        logf_("transfer thread ok"); else logf_("transfer thread FAILED");
    flushQ();

    /* 开机自愈：卡上存在 awake.flag 时，起来 3 s 后自动关闭自动休眠。 */
    {
        svcSleepThread(3000000000ULL);
        bool flag = false;
        FsFileSystem sdw;
        if (R_SUCCEEDED(fsOpenSdCardFileSystem(&sdw))) {
            FsFile ff;
            if (R_SUCCEEDED(fsFsOpenFile(&sdw, AWAKE_FLAG_PATH, FsOpenMode_Read, &ff))) {
                fsFileClose(&ff); flag = true;
            }
            fsFsClose(&sdw);
        }
        if (!flag) {
            logf_("boot: awake.flag 不存在，保持系统默认休眠策略");
        } else if (R_SUCCEEDED(setAutoSleep(true))) {
            logf_("boot: 已关闭自动休眠");
        } else {
            logf_("boot: 关闭自动休眠失败");
        }
        flushQ();
    }

    u32 tick = 0, last_heal = 0;
    while (true) {
        if (!g_send_ok && (tick - last_heal) >= 6) { netHeal(); last_heal = tick; }
        flushQ();
        if ((tick % 12) == 0) {
            logf_("tick %06u up=%d wsd=%d wok=%d lines=%u wrc=0x%08x reopen=%u tcp=%u jobs=%u ql=%u last=%s",
                  tick, (int)g_send_ok, (int)g_w_sd, (int)g_w_ok, g_lines, g_wrc, g_reopen, g_tcp_conns, g_worker_ok, (unsigned)g_ql, g_lastcmd);
            flushQ();
        }
        tick++;
        svcSleepThread(5000000000ULL);
    }
    return 0;
}
