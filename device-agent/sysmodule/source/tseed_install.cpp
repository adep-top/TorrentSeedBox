// =============================================================================
// tseed_install.cpp — headless NSP installer running inside the sysmodule.
// Flow: parse PFS0 -> ncm placeholders -> stream NCA bytes -> register ->
//       import ticket (es) -> read CNMT back through ContentMeta fs ->
//       ncmContentMetaDatabaseSet/Commit -> ns push application record.
// Every step logs; any failure returns an error code instead of crashing.
// =============================================================================
#include <switch.h>

#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <string>
#include <vector>

#include "nsp_header.h"
#include "cnmt_parser.h"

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

bool endsWithInsensitive(const std::string& v, const char* suffix) {
    size_t n = strlen(suffix);
    if (v.size() < n) return false;
    const char* p = v.c_str() + (v.size() - n);
    for (size_t i = 0; i < n; ++i) {
        char a = p[i], b = suffix[i];
        if (a >= 'A' && a <= 'Z') a = (char)(a - 'A' + 'a');
        if (b >= 'A' && b <= 'Z') b = (char)(b - 'A' + 'a');
        if (a != b) return false;
    }
    return true;
}

// ---- NS: push application record (Awoo style, cmd 16) ----------------------
#pragma pack(push, 1)
struct CsRecord { NcmContentMetaKey key; u64 storage_id; };
#pragma pack(pop)

Result nsPushRecord(u64 app_id, u8 type, const CsRecord* recs, s32 count) {
    Service am;
    Result rc = nsGetApplicationManagerInterface(&am);
    if (R_FAILED(rc)) return rc;
    struct {
        u8 record_type;
        u8 pad[7];
        u64 application_id;
    } in = {};
    in.record_type = type;
    in.application_id = app_id;
    rc = serviceDispatchIn(&am, 16, in,
        .buffer_attrs = { SfBufferAttr_In | SfBufferAttr_HipcMapAlias },
        .buffers = { { recs, (size_t)count * sizeof(CsRecord) } });
    serviceClose(&am);
    return rc;
}

// ---- ES: import ticket (cmd 1) ---------------------------------------------
Result esImportTicket(const void* tik, size_t tik_size, const void* cert, size_t cert_size) {
    Service es;
    Result rc = smGetService(&es, "es");
    if (R_FAILED(rc)) return rc;
    if (cert && cert_size) {
        rc = serviceDispatch(&es, 1,
            .buffer_attrs = { SfBufferAttr_In | SfBufferAttr_HipcMapAlias,
                              SfBufferAttr_In | SfBufferAttr_HipcMapAlias },
            .buffers = { { tik, tik_size }, { cert, cert_size } });
    } else {
        rc = serviceDispatch(&es, 1,
            .buffer_attrs = { SfBufferAttr_In | SfBufferAttr_HipcMapAlias },
            .buffers = { { tik, tik_size } });
    }
    serviceClose(&es);
    return rc;
}

} // namespace

// Returns 0 on success, negative on failure. `out` gets a short summary.
extern "C" int tseed_install_nsp(const char* path, char* out, int outsz) {
    char msg[160] = "?";
    const size_t kChunk = 1024 * 1024;

    FsFileSystem sd = {};
    FsFile nsp = {};
    NcmContentStorage cs = {};
    NcmContentMetaDatabase db = {};
    u8* buf = nullptr;
    bool ncm_up = false, cs_open = false, db_open = false, sd_open = false, nsp_open = false;
    std::vector<NcmContentId> done_ids;

    auto fail = [&](const char* tag, Result rc) -> int {
        snprintf(msg, sizeof(msg), "%s rc=0x%08x", tag, (unsigned)rc);
        L("install: FAIL %s", msg);
        return -1;
    };
    auto step = [&](const char* what) { snprintf(msg, sizeof(msg), "%s", what); };

#define TSEED_TRY(cond, tag) do { if (!(cond)) { return fail(tag, rc); } } while (0)

    auto run = [&]() -> int {
        Result rc = fsOpenSdCardFileSystem(&sd);
        if (R_FAILED(rc)) return fail("sd", rc);
        sd_open = true;
        rc = fsFsOpenFile(&sd, path, FsOpenMode_Read, &nsp);
        if (R_FAILED(rc)) return fail("open nsp", rc);
        nsp_open = true;

        s64 fsize = 0;
        fsFileGetSize(&nsp, &fsize);
        size_t want = 96 * 1024;
        if ((s64)want > fsize) want = (size_t)fsize;
        std::vector<unsigned char> head(want);
        u64 got = 0;
        rc = fsFileRead(&nsp, 0, head.data(), want, 0, &got);
        if (R_FAILED(rc) || got < 0x20) return fail("read header", rc);
        installer::NspHeader hdr;
        if (!hdr.parse(head.data(), (size_t)got)) { step("pfs0 parse failed"); return -3; }
        L("install: nsp size=%lld files=%u dataOff=%llu", (long long)fsize,
          (unsigned)hdr.fileCount(), (unsigned long long)hdr.dataRegionOffset());

        const installer::NspFileEntry* cnmt_e = hdr.findByType(installer::NspEntryType::CnmtNca);
        if (!cnmt_e) { step("no cnmt.nca in nsp"); return -4; }

        rc = ncmInitialize();
        if (R_FAILED(rc) && rc != 0x40a) return fail("ncmInitialize", rc);
        ncm_up = true;
        rc = ncmOpenContentStorage(&cs, NcmStorageId_SdCard);
        if (R_FAILED(rc)) return fail("ncmOpenContentStorage", rc);
        cs_open = true;
        rc = ncmOpenContentMetaDatabase(&db, NcmStorageId_SdCard);
        if (R_FAILED(rc)) return fail("ncmOpenContentMetaDatabase", rc);
        db_open = true;

        buf = (u8*)malloc(kChunk);
        if (!buf) { step("nomem"); return -5; }

        int nca_done = 0;
        for (const auto& e : hdr.entries()) {
            if (e.type != installer::NspEntryType::Nca && e.type != installer::NspEntryType::CnmtNca) continue;
            const u64 abs_off = hdr.dataRegionOffset() + e.offset;
            L("install: nca %s size=%llu", e.name.c_str(), (unsigned long long)e.size);

            NcmPlaceHolderId ph = {};
            rc = ncmContentStorageGeneratePlaceHolderId(&cs, &ph);
            if (R_FAILED(rc)) return fail("genPlaceHolderId", rc);
            ncmContentStorageDeletePlaceHolder(&cs, &ph);
            rc = ncmContentStorageCreatePlaceHolder(&cs, &e.content_id, &ph, (s64)e.size);
            if (R_FAILED(rc)) return fail("createPlaceHolder", rc);

            u64 off = 0;
            while (off < e.size) {
                size_t wn = (size_t)((e.size - off) > kChunk ? kChunk : (e.size - off));
                u64 g = 0;
                rc = fsFileRead(&nsp, (s64)(abs_off + off), buf, wn, 0, &g);
                if (R_FAILED(rc) || g != wn) {
                    snprintf(msg, sizeof(msg), "nsp read @%llu rc=0x%08x got=%llu/%zu",
                             (unsigned long long)(abs_off + off), (unsigned)rc,
                             (unsigned long long)g, wn);
                    L("install: FAIL %s", msg);
                    ncmContentStorageDeletePlaceHolder(&cs, &ph);
                    return -6;
                }
                size_t w = 0;
                while (w < wn) {
                    size_t part = wn - w;
                    if (part > 512 * 1024) part = 512 * 1024;
                    rc = ncmContentStorageWritePlaceHolder(&cs, &ph, (s64)(off + w), buf + w, part);
                    if (R_FAILED(rc)) {
                        ncmContentStorageDeletePlaceHolder(&cs, &ph);
                        return fail("writePlaceHolder", rc);
                    }
                    w += part;
                }
                off += wn;
            }
            rc = ncmContentStorageFlushPlaceHolder(&cs);
            if (R_FAILED(rc)) return fail("flushPlaceHolder", rc);

            bool existed = false;
            if (R_FAILED(ncmContentStorageHas(&cs, &existed, &e.content_id))) existed = false;
            ncmContentStorageDelete(&cs, &e.content_id);
            rc = ncmContentStorageRegister(&cs, &e.content_id, &ph);
            if (R_FAILED(rc)) return fail("register content", rc);
            if (!existed) done_ids.push_back(e.content_id);
            ++nca_done;
            L("install: registered nca #%d", nca_done);
        }

        {
            const installer::NspFileEntry* tik = hdr.findByType(installer::NspEntryType::Ticket);
            const installer::NspFileEntry* cert = hdr.findByType(installer::NspEntryType::Cert);
            if (tik) {
                std::vector<u8> tb((size_t)tik->size), cb;
                u64 g = 0;
                rc = fsFileRead(&nsp, (s64)(hdr.dataRegionOffset() + tik->offset), tb.data(), tb.size(), 0, &g);
                if (R_SUCCEEDED(rc) && g == tb.size()) {
                    if (cert) {
                        cb.resize((size_t)cert->size);
                        u64 g2 = 0;
                        if (R_FAILED(fsFileRead(&nsp, (s64)(hdr.dataRegionOffset() + cert->offset),
                                                cb.data(), cb.size(), 0, &g2)) || g2 != cb.size()) cb.clear();
                    }
                    Result trc = esImportTicket(tb.data(), tb.size(), cb.empty() ? nullptr : cb.data(), cb.size());
                    L("install: esImportTicket rc=0x%08x%s", (unsigned)trc, R_SUCCEEDED(trc) ? " ok" : " (ignored)");
                } else {
                    L("install: ticket read failed rc=0x%08x", (unsigned)rc);
                }
            } else {
                L("install: no ticket in nsp");
            }
        }

        std::vector<u8> cnmt_raw;
        {
            char cpath[FS_MAX_PATH] = {};
            NcmContentId cid = cnmt_e->content_id;
            rc = ncmContentStorageGetPath(&cs, cpath, sizeof(cpath), &cid);
            if (R_FAILED(rc)) return fail("GetPath(cnmt)", rc);
            L("install: cnmt path %.120s", cpath);

            std::string cnmt_name;
            for (int attempt = 0; attempt < 2 && cnmt_name.empty(); ++attempt) {
                FsFileSystem meta_fs = {};
                Result orc = fsOpenFileSystemWithId(&meta_fs, 0, FsFileSystemType_ContentMeta, cpath,
                                                    attempt == 0 ? FsContentAttributes_None : FsContentAttributes_All);
                if (R_FAILED(orc)) { L("install: open meta fs rc=0x%08x", (unsigned)orc); continue; }
                FsDir dir = {};
                orc = fsFsOpenDirectory(&meta_fs, "/", FsDirOpenMode_ReadFiles, &dir);
                if (R_FAILED(orc)) { L("install: open meta dir rc=0x%08x", (unsigned)orc); fsFsClose(&meta_fs); continue; }
                for (;;) {
                    FsDirectoryEntry ents[8] = {};
                    s64 cnt = 0;
                    orc = fsDirRead(&dir, &cnt, 8, ents);
                    if (R_FAILED(orc) || cnt <= 0) break;
                    for (s64 i = 0; i < cnt; ++i) {
                        if (ents[i].type != FsDirEntryType_File) continue;
                        std::string nm(ents[i].name);
                        if (endsWithInsensitive(nm, ".cnmt")) { cnmt_name = nm; break; }
                    }
                }
                fsDirClose(&dir);
                fsFsClose(&meta_fs);
            }
            if (cnmt_name.empty()) { step("no .cnmt in ContentMeta fs"); return -7; }

            FsFileSystem meta_fs = {};
            rc = fsOpenFileSystemWithId(&meta_fs, 0, FsFileSystemType_ContentMeta, cpath, FsContentAttributes_None);
            if (R_FAILED(rc)) rc = fsOpenFileSystemWithId(&meta_fs, 0, FsFileSystemType_ContentMeta, cpath, FsContentAttributes_All);
            if (R_FAILED(rc)) return fail("reopen ContentMeta fs", rc);

            char full[FS_MAX_PATH];
            snprintf(full, sizeof(full), "/%s", cnmt_name.c_str());
            FsFile cf = {};
            rc = fsFsOpenFile(&meta_fs, full, FsOpenMode_Read, &cf);
            if (R_FAILED(rc)) { fsFsClose(&meta_fs); return fail("open cnmt file", rc); }
            s64 csz = 0;
            fsFileGetSize(&cf, &csz);
            if (csz <= 0 || csz > 4 * 1024 * 1024) { fsFileClose(&cf); fsFsClose(&meta_fs); step("bad cnmt size"); return -8; }
            cnmt_raw.resize((size_t)csz);
            u64 g2 = 0;
            rc = fsFileRead(&cf, 0, cnmt_raw.data(), cnmt_raw.size(), 0, &g2);
            fsFileClose(&cf);
            fsFsClose(&meta_fs);
            if (R_FAILED(rc) || g2 != cnmt_raw.size()) return fail("read cnmt", rc);
            L("install: cnmt from metafs size=%u", (unsigned)cnmt_raw.size());
        }

        installer::CnmtData cnmt;
        if (!installer::CnmtParser::parse(cnmt_raw.data(), cnmt_raw.size(), cnmt)) {
            step("cnmt parse failed");
            return -9;
        }
        cnmt.raw_data = cnmt_raw;
        L("install: cnmt title=0x%016llX ver=%u type=0x%02X contents=%u ncontent_meta=%u",
          (unsigned long long)cnmt.title_id, (unsigned)cnmt.version,
          (unsigned)cnmt.meta_type, (unsigned)cnmt.content_count, (unsigned)cnmt.content_meta_count);

        std::vector<NcmContentInfo> infos;
        infos.reserve(cnmt.contents.size() + 1);
        {
            NcmContentInfo ci = {};
            ci.content_id = cnmt_e->content_id;
            ncmU64ToContentInfoSize((u64)cnmt_e->size, &ci);
            ci.content_type = NcmContentType_Meta;
            ci.id_offset = 0;
            infos.push_back(ci);
        }
        for (const auto& ce : cnmt.contents) {
            if ((u8)ce.type > 5) continue;
            NcmContentInfo ci = {};
            memcpy(ci.content_id.c, ce.content_id, 16);
            ncmU64ToContentInfoSize(ce.size, &ci);
            ci.content_type = (NcmContentType)(u8)ce.type;
            ci.id_offset = ce.id_offset;
            infos.push_back(ci);
        }
        if (infos.empty()) { step("no content infos"); return -10; }

        u16 ext = cnmt.extended_header_size;
        if (cnmt.raw_data.size() < (size_t)(0x20 + ext)) ext = 0;
        size_t patch_ext = 0;
        if (cnmt.meta_type == 0x81 && ext >= sizeof(NcmPatchMetaExtendedHeader)) {
            const auto* ph = (const NcmPatchMetaExtendedHeader*)(cnmt.raw_data.data() + 0x20);
            patch_ext = ph->extended_data_size;
        }
        size_t tail_off = 0x20u + (size_t)cnmt.extended_header_size + (size_t)cnmt.content_count * 0x38u;
        u16 meta_count = cnmt.content_meta_count;
        size_t meta_infos_size = (size_t)meta_count * sizeof(NcmContentMetaInfo);
        if (cnmt.raw_data.size() < tail_off || (cnmt.raw_data.size() - tail_off) < meta_infos_size) {
            meta_count = 0;
            meta_infos_size = 0;
        }

        size_t buf_size = sizeof(NcmContentMetaHeader) + ext
                        + infos.size() * sizeof(NcmContentInfo)
                        + meta_infos_size + patch_ext;
        std::vector<u8> mb(buf_size, 0);
        auto* h = (NcmContentMetaHeader*)mb.data();
        h->extended_header_size = ext;
        h->content_count = (u16)infos.size();
        h->content_meta_count = meta_count;
        h->attributes = cnmt.attributes;
        h->storage_id = 0;

        size_t w = sizeof(NcmContentMetaHeader);
        if (ext) {
            memcpy(mb.data() + w, cnmt.raw_data.data() + 0x20, ext);
            if ((cnmt.meta_type == 0x80 || cnmt.meta_type == 0x81) && ext >= 12) {
                u32* rsv = (u32*)(mb.data() + w + 8);
                if (*rsv) { L("install: zeroing required_system_version=0x%08x", *rsv); *rsv = 0; }
            }
            w += ext;
        }
        memcpy(mb.data() + w, infos.data(), infos.size() * sizeof(NcmContentInfo));
        w += infos.size() * sizeof(NcmContentInfo);
        if (meta_infos_size) {
            memcpy(mb.data() + w, cnmt.raw_data.data() + tail_off, meta_infos_size);
            w += meta_infos_size;
        }
        if (patch_ext && cnmt.raw_data.size() >= tail_off + meta_infos_size + patch_ext) {
            memcpy(mb.data() + w, cnmt.raw_data.data() + tail_off + meta_infos_size, patch_ext);
        }

        NcmContentMetaKey key = cnmt.toKey();
        rc = ncmContentMetaDatabaseSet(&db, &key, mb.data(), mb.size());
        if (R_FAILED(rc)) return fail("MetaDatabaseSet", rc);
        rc = ncmContentMetaDatabaseCommit(&db);
        if (R_FAILED(rc)) return fail("MetaDatabaseCommit", rc);
        L("install: meta committed id=0x%016llX ver=%u", (unsigned long long)key.id, (unsigned)key.version);

        {
            u64 base = cnmt.title_id;
            if (cnmt.meta_type == 0x81) base ^= 0x800ULL;
            else if (cnmt.meta_type == 0x82) base = (base ^ 0x1000ULL) & ~0xFFFULL;
            rc = nsInitialize();
            if (R_SUCCEEDED(rc) || rc == 0x40a) {
                CsRecord rec = {};
                rec.key = key;
                rec.storage_id = NcmStorageId_SdCard;
                Result nrc = nsPushRecord(base, 0x3, &rec, 1);
                L("install: nsPushApplicationRecord rc=0x%08x%s", (unsigned)nrc,
                  R_SUCCEEDED(nrc) ? " ok" : " FAILED");
            } else {
                L("install: nsInitialize rc=0x%08x", (unsigned)rc);
            }
        }

        snprintf(msg, sizeof(msg), "id=0x%016llX v%u type=0x%02X contents=%u",
                 (unsigned long long)cnmt.title_id, (unsigned)cnmt.version,
                 (unsigned)cnmt.meta_type, (unsigned)cnmt.content_count);
        return 0;
    };

    int ret = run();
#undef TSEED_TRY

    free(buf);
    if (ret != 0 && cs_open) {
        for (auto& id : done_ids) ncmContentStorageDelete(&cs, &id);
        if (!done_ids.empty()) L("install: rolled back %u contents", (unsigned)done_ids.size());
    }
    if (db_open) ncmContentMetaDatabaseClose(&db);
    if (cs_open) ncmContentStorageClose(&cs);
    if (ncm_up) ncmExit();
    if (nsp_open) fsFileClose(&nsp);
    if (sd_open) fsFsClose(&sd);
    snprintf(out, outsz, "%s", msg);
    return ret;
}
