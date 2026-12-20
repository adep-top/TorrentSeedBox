#include <switch.h>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <string>
#include <vector>
#include "nsp_header.h"

extern "C" void tseed_log_cb(const char* s);

extern "C" int tseed_probe_nsp(const char* path, char* out, int outsz) {
    FsFileSystem sd; FsFile f;
    if (R_FAILED(fsOpenSdCardFileSystem(&sd))) { snprintf(out, outsz, "sd fail"); return -1; }
    if (R_FAILED(fsFsOpenFile(&sd, path, FsOpenMode_Read, &f))) { fsFsClose(&sd); snprintf(out, outsz, "open fail"); return -1; }
    s64 size = 0; fsFileGetSize(&f, &size);
    size_t want = 96 * 1024;
    if ((s64)want > size) want = (size_t)size;
    std::vector<unsigned char> head(want);
    u64 got = 0;
    if (R_FAILED(fsFileRead(&f, 0, head.data(), want, 0, &got)) || got == 0) {
        fsFileClose(&f); fsFsClose(&sd);
        snprintf(out, outsz, "read fail");
        return -1;
    }
    want = (size_t)got;
    fsFileClose(&f); fsFsClose(&sd);

    installer::NspHeader hdr;
    if (!hdr.parse(head.data(), want)) { snprintf(out, outsz, "parse fail (%u B)", (unsigned)want); return -2; }

    char line[192];
    snprintf(line, sizeof(line), "nsp probe: size=%lld files=%u dataOff=%llu",
             (long long)size, (unsigned)hdr.fileCount(), (unsigned long long)hdr.dataRegionOffset());
    tseed_log_cb(line);
    int nca = 0, cnmt = 0, tik = 0;
    for (const auto& e : hdr.entries()) {
        snprintf(line, sizeof(line), "  %s %llu @%llu", e.name.c_str(),
                 (unsigned long long)e.size, (unsigned long long)e.offset);
        tseed_log_cb(line);
        switch (e.type) {
            case installer::NspEntryType::Nca: nca++; break;
            case installer::NspEntryType::CnmtNca: cnmt++; break;
            case installer::NspEntryType::Ticket: tik++; break;
            default: break;
        }
    }
    snprintf(out, outsz, "files=%u nca=%d cnmt=%d tik=%d size=%lld",
             (unsigned)hdr.fileCount(), nca, cnmt, tik, (long long)size);
    return (int)hdr.fileCount();
}
