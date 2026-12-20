// =============================================================================
// tseed_manage.cpp — v22 管理能力：应用列表 / 卸载 / 电源信息 / 截图探针
// 全部为「失败就返回错误码」的探测式实现，不抛出、不退出进程。
// =============================================================================
#include <switch.h>

#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

extern "C" void tseed_send(int c, const char* buf, long len);
extern "C" void tseed_log_cb(const char* s);

namespace {

void L(const char* fmt, ...) {
    char b[384];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    tseed_log_cb(b);
}

void say(int c, const char* fmt, ...) {
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    if (n > 0) tseed_send(c, b, n);
}

} // namespace

// ---------------------------------------------------------------------------
// PWR：电量 / 充电 / 温度 / 存储 / 运行时长
// ---------------------------------------------------------------------------
extern "C" int tseed_power(char* out, int outsz) {
    u32 pct = 0xFFFFFFFFu;
    int charger = -1;
    bool charging_enabled = false;
    double raw = -1.0;
    Result rc_psm = psmInitialize();
    if (R_SUCCEEDED(rc_psm)) {
        psmGetBatteryChargePercentage(&pct);
        PsmChargerType ct = PsmChargerType_Unconnected;
        if (R_SUCCEEDED(psmGetChargerType(&ct))) charger = (int)ct;
        psmIsBatteryChargingEnabled(&charging_enabled);
        psmGetRawBatteryChargePercentage(&raw);
        psmExit();
    }

    s32 tmp_pcb = -1000, tmp_soc = -1000;
    Result rc_ts = tsInitialize();
    if (R_SUCCEEDED(rc_ts)) {
        tsGetTemperatureMilliC(TsLocation_Internal, &tmp_pcb);
        tsGetTemperatureMilliC(TsLocation_External, &tmp_soc);
        tsExit();
    }

    u64 total = 0, freeb = 0;
    FsFileSystem sd = {};
    if (R_SUCCEEDED(fsOpenSdCardFileSystem(&sd))) {
        s64 tv = 0, fv = 0;
        fsFsGetTotalSpace(&sd, "/", &tv);
        fsFsGetFreeSpace(&sd, "/", &fv);
        total = (u64)tv; freeb = (u64)fv;
        fsFsClose(&sd);
    }

    u32 ip = 0; nifmGetCurrentIpAddress(&ip);

    snprintf(out, outsz,
             "PWR psm=0x%08x ts=0x%08x battery=%d raw=%.2f charger=%d chg_en=%d pcb_mc=%d soc_mc=%d "
             "sd_total=%llu sd_free=%llu ip=%u.%u.%u.%u\n",
             (unsigned)rc_psm, (unsigned)rc_ts, pct > 100 ? -1 : (int)pct, raw, charger,
             (int)charging_enabled, (int)tmp_pcb, (int)tmp_soc,
             (unsigned long long)total, (unsigned long long)freeb,
             (unsigned)(ip & 0xFF), (unsigned)((ip >> 8) & 0xFF),
             (unsigned)((ip >> 16) & 0xFF), (unsigned)((ip >> 24) & 0xFF));
    return 0;
}

// ---------------------------------------------------------------------------
// APP LIST：已安装应用，走 ncm 内容数据库（不依赖 ns，实测 ns 列表接口在本环境
// 返回 0xe401，见 v22 探针记录）
//   A <titleid> v=<version> st=<sd|nand> type=<0x80|0x81|0x82>
// ---------------------------------------------------------------------------
namespace {

int listOnStorage(int c, NcmStorageId sid, const char* tag, int* count) {
    NcmContentMetaDatabase db = {};
    Result rc = ncmOpenContentMetaDatabase(&db, sid);
    if (R_FAILED(rc)) return (int)rc;
    static NcmApplicationContentMetaKey keys[1024];
    s32 tot = 0, wr = 0;
    rc = ncmContentMetaDatabaseListApplication(&db, &tot, &wr, keys, 1024, NcmContentMetaType_Unknown);
    if (R_FAILED(rc)) { ncmContentMetaDatabaseClose(&db); return (int)rc; }
    if (wr > 1024) wr = 1024;
    for (s32 i = 0; i < wr; ++i) {
        say(c, "A %016llx v=%u st=%s type=%02x\n",
            (unsigned long long)keys[i].application_id, (unsigned)keys[i].key.version, tag,
            (unsigned)keys[i].key.type);
    }
    *count += wr;
    ncmContentMetaDatabaseClose(&db);
    L("applist: %s wr=%d tot=%d", tag, (int)wr, (int)tot);
    say(c, "# %s wr=%d tot=%d\n", tag, (int)wr, (int)tot);
    return 0;
}

} // namespace

extern "C" int tseed_app_list(int c) {
    int count = 0;
    Result rsd = (Result)listOnStorage(c, NcmStorageId_SdCard, "sd", &count);
    Result rnd = (Result)listOnStorage(c, NcmStorageId_BuiltInUser, "nand", &count);
    tseed_send(c, "OK\n", 3);
    say(c, "APP LIST count=%d sd_rc=0x%08x nand_rc=0x%08x\n", count, (unsigned)rsd, (unsigned)rnd);
    tseed_send(c, "END\n", 4);
    return count;
}

// ---------------------------------------------------------------------------
// APP NAME <titleid>：单独取名字（NS control data）。失败就返回 rc，便于定性
// 是「接口不可用」还是「某个游戏取不到」
// ---------------------------------------------------------------------------
extern "C" int tseed_app_name(int c, u64 tid) {
    NsApplicationControlData* cd = (NsApplicationControlData*)malloc(sizeof(NsApplicationControlData));
    if (!cd) { tseed_send(c, "ERR mem\n", 8); return -1; }
    u64 actual = 0;
    Result rc = nsGetApplicationControlData(NsApplicationControlSource_Storage, tid, cd,
                                            sizeof(NsApplicationControlData), &actual);
    char name[0x210];
    snprintf(name, sizeof(name), "-");
    char ver[0x14];
    snprintf(ver, sizeof(ver), "-");
    if (R_SUCCEEDED(rc)) {
        snprintf(ver, sizeof(ver), "%s", (const char*)cd->nacp.display_version);
        NacpLanguageEntry* le = nullptr;
        if (R_SUCCEEDED(nsGetApplicationDesiredLanguage(&cd->nacp, &le)) && le && le->name[0])
            snprintf(name, sizeof(name), "%s", (const char*)le->name);
    }
    say(c, "NAME %016llx rc=0x%08x v=%s name=%s\n", (unsigned long long)tid, (unsigned)rc, ver, name);
    free(cd);
    return R_SUCCEEDED(rc) ? 0 : -1;
}

// ---------------------------------------------------------------------------
// APP DEL <titleid>：按 ncm 内容 -> 元数据 -> NS 记录 的顺序卸载
// 覆盖 Application / Patch / AddOnContent（addon 的 id = tid + 0x1000 段）
// ---------------------------------------------------------------------------
namespace {

struct DelStat { int metas; int contents; int storages_ok; };

int uninstallOnStorage(NcmStorageId sid, u64 tid, DelStat* st) {
    NcmContentMetaDatabase db = {};
    Result rc = ncmOpenContentMetaDatabase(&db, sid);
    if (R_FAILED(rc)) return (int)rc;

    // 本体：tid 低 12 位为 0，连同同基座的更新（patch id = tid + 0x800）一起删；
    // DLC：精确匹配单个 id，避免误伤同基座其它 DLC
    u64 lo = tid, hi = tid;
    if ((tid & 0xFFFULL) == 0) hi = tid + 0x7FFULL;

    NcmContentMetaKey keys[32];
    s32 tot = 0, wr = 0;
    rc = ncmContentMetaDatabaseList(&db, &tot, &wr, keys, 32, NcmContentMetaType_Unknown,
                                    0, lo, hi, NcmContentInstallType_Unknown);
    if (R_FAILED(rc)) { ncmContentMetaDatabaseClose(&db); return (int)rc; }
    if (wr > 32) wr = 32;

    if (wr > 0) {
        NcmContentStorage cs = {};
        Result rc_cs = ncmOpenContentStorage(&cs, sid);
        for (s32 i = 0; i < wr; ++i) {
            NcmContentInfo infos[16];
            s32 inscribed = 0;
            Result ric = ncmContentMetaDatabaseListContentInfo(&db, &inscribed, infos, 16, &keys[i], 0);
            if (R_SUCCEEDED(ric) && R_SUCCEEDED(rc_cs)) {
                for (s32 k = 0; k < inscribed && k < 16; ++k) {
                    Result rcd = ncmContentStorageDelete(&cs, &infos[k].content_id);
                    if (R_SUCCEEDED(rcd)) st->contents++;
                    else L("appdel: content 0x%08x rc=0x%08x", (unsigned)infos[k].content_type, (unsigned)rcd);
                }
            }
            Result rrm = ncmContentMetaDatabaseRemove(&db, &keys[i]);
            if (R_SUCCEEDED(rrm)) st->metas++;
            else L("appdel: remove type=%u rc=0x%08x", (unsigned)keys[i].type, (unsigned)rrm);
        }
        if (R_SUCCEEDED(rc_cs)) ncmContentStorageClose(&cs);
        Result rcm = ncmContentMetaDatabaseCommit(&db);
        if (R_FAILED(rcm)) L("appdel: commit rc=0x%08x", (unsigned)rcm);
        st->storages_ok++;
    }
    ncmContentMetaDatabaseClose(&db);
    return 0;
}

} // namespace

extern "C" int tseed_app_uninstall(int c, u64 tid) {
    DelStat st = {0, 0, 0};
    Result r1 = (Result)uninstallOnStorage(NcmStorageId_SdCard, tid, &st);
    Result r2 = (Result)uninstallOnStorage(NcmStorageId_BuiltInUser, tid, &st);

    s32 left = -1;
    NcmContentMetaKey k = {};
    NcmContentMetaDatabase db = {};
    if (R_SUCCEEDED(ncmOpenContentMetaDatabase(&db, NcmStorageId_SdCard))) {
        if (R_SUCCEEDED(ncmContentMetaDatabaseGetLatestContentMetaKey(&db, &k, tid))) left = 1;
        ncmContentMetaDatabaseClose(&db);
    }

    Result r3 = nsDeleteApplicationEntity(tid);
    say(c, "APP DEL tid=%016llx metas=%d contents=%d sd_rc=0x%08x nand_rc=0x%08x left=%d ns_rc=0x%08x\n",
        (unsigned long long)tid, st.metas, st.contents, (unsigned)r1, (unsigned)r2, left, (unsigned)r3);
    L("appdel: tid=%016llx metas=%d contents=%d left=%d ns=0x%08x",
      (unsigned long long)tid, st.metas, st.contents, left, (unsigned)r3);
    return st.metas > 0 ? 0 : -1;
}

// ---------------------------------------------------------------------------
// SHOT：截屏探针
// 路 A：appletSaveCurrentScreenshot（系统自己截当前 applet 图层，无需缓冲区）
// 路 B：caps:su 直接存一张 1280x720 纯色图，用于验证相册写入是否可用
// ---------------------------------------------------------------------------
extern "C" int tseed_shot(int c) {
    Result ra = appletSaveCurrentScreenshot(AlbumReportOption_Disable);

    Result rb = 1, rcinit = capssuInitialize();
    if (R_SUCCEEDED(rcinit)) {
        const size_t sz = 0x384000;  // 1280*720*4
        void* buf = malloc(sz);
        if (buf) {
            memset(buf, 0, sz);
            CapsApplicationAlbumEntry entry = {};
            rb = capssuSaveScreenShot(buf, sz, AlbumReportOption_Disable, AlbumImageOrientation_Unknown0, &entry);
            free(buf);
        }
        capssuExit();
    }
    say(c, "SHOT applet_rc=0x%08x capssu_init=0x%08x capssu_rc=0x%08x\n",
        (unsigned)ra, (unsigned)rcinit, (unsigned)rb);
    L("shot: applet=0x%08x capssu_init=0x%08x capssu=0x%08x", (unsigned)ra, (unsigned)rcinit, (unsigned)rb);
    return R_SUCCEEDED(ra) ? 0 : -1;
}
