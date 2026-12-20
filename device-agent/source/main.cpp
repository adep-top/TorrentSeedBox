// =============================================================================
// TorrentSeedBox 设备端 Agent（headless）
//
// 目标：把 Web 端下发的 NSP 装进 Switch，出现在主页。无 UI，靠 log.txt / result.txt 判读。
// 安装核心复用 TorrentShopNX 的 installer（placeholder → 写 → register → cnmt → ns），
// 这条链路已在该固件上验证可用。
//
// 配置：sdmc:/switch/agent/config.ini
//   nsp=/switch/agent/test.nsp     本地已存在的 NSP（第一版用文件源跑通安装闭环）
//   storage=sd | nand
// =============================================================================

#include <switch.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <string>
#include <atomic>
#include <chrono>
#include <thread>

#include "datasource/file_data_source.h"
#include "installer/hybrid_nsp_installer.h"
#include "utils/log.h"

static const char* kCfgPath = "sdmc:/switch/agent/config.ini";
static const char* kResPath = "sdmc:/switch/agent/result.txt";

static std::string trim(const std::string& s) {
    size_t b = s.find_first_not_of(" \t\r\n");
    if (b == std::string::npos) return "";
    size_t e = s.find_last_not_of(" \t\r\n");
    return s.substr(b, e - b + 1);
}

static std::string cfgGet(const char* path, const char* key) {
    FILE* f = std::fopen(path, "r");
    if (!f) return "";
    char line[1024];
    std::string out;
    const std::string k(key);
    while (std::fgets(line, sizeof(line), f)) {
        std::string s = trim(std::string(line));
        if (s.empty() || s[0] == '#' || s[0] == ';') continue;
        size_t eq = s.find('=');
        if (eq == std::string::npos) continue;
        if (trim(s.substr(0, eq)) == k) out = trim(s.substr(eq + 1));
    }
    std::fclose(f);
    return out;
}

static const char* stateName(installer::InstallState s) {
    switch (s) {
        case installer::InstallState::Idle:                 return "idle";
        case installer::InstallState::ParsingHeader:        return "parsing_header";
        case installer::InstallState::CreatingPlaceHolders: return "creating_placeholders";
        case installer::InstallState::Streaming:            return "streaming";
        case installer::InstallState::InstallingTickets:    return "installing_tickets";
        case installer::InstallState::RegisteringMeta:      return "registering_meta";
        case installer::InstallState::Completed:            return "completed";
        case installer::InstallState::Failed:               return "failed";
        case installer::InstallState::Cancelled:            return "cancelled";
    }
    return "unknown";
}

static void writeResult(const std::string& line) {
    FILE* rf = std::fopen(kResPath, "w");
    if (!rf) return;
    std::fprintf(rf, "%s\n", line.c_str());
    std::fclose(rf);
}

// 不退出，原地驻留。
//
// 为什么：这个 nro 由 hbl 加载（相册 → sphaira → nro）。实测任何 nro 从这里
// 返回都会把 hbloader 自己带崩（sdmc:/atmosphere/crash_reports 里
// Process Name: hbloader、Data Abort、Fault Address 0，连 139 KB 的空壳 nro
// 也一样），用户侧看到的就是大气层蓝屏 + 必须重启。
// 所以跑完就停在这儿：用户按 Home 回主页，需要时从主页把本程序关掉，
// 这条路径不经过 hbl 的返回逻辑。
static void parkForever() {
    util::logLine("agent: parked (press HOME to leave, close from home menu)");
    std::printf("\n按 HOME 回主页，再从主页菜单关闭本程序。\n");
    std::printf("不要等它自己退出——hbl 的返回路径会蓝屏。\n");
    for (;;) {
        consoleUpdate(NULL);
        svcSleepThread(250000000ULL);
    }
}

// 没写 nsp= 时，自动在 sdmc:/switch/agent/ 下找第一个 .nsp，
// 省掉“上卡还要手改配置”这一步。
static std::string findFirstNsp(const char* dir, std::string& err) {
    DIR* d = opendir(dir);
    if (!d) { err = "opendir failed"; return ""; }
    std::string found;
    while (struct dirent* e = readdir(d)) {
        std::string n(e->d_name);
        if (n.size() > 4 && (n.compare(n.size() - 4, 4, ".nsp") == 0 ||
                             n.compare(n.size() - 4, 4, ".NSP") == 0)) {
            found = std::string(dir) + "/" + n;
            break;
        }
    }
    closedir(d);
    return found;
}

int main(int argc, char** argv) {
    // 结束后不退出，见 parkForever() 的说明。

    consoleInit(NULL);
    util::logInit();

    std::printf("TorrentSeedBox Agent 0.1\n");
    util::logLine("agent: start");

    std::string nsp = cfgGet(kCfgPath, "nsp");
    std::string storage = cfgGet(kCfgPath, "storage");
    if (argc > 1 && argv[1] && argv[1][0]) nsp = argv[1];

    if (nsp.empty()) {
        std::string err;
        nsp = findFirstNsp("sdmc:/switch/agent", err);
        if (!nsp.empty()) util::logLine("agent: auto-picked " + nsp);
    }

    std::printf("config: %s\n", kCfgPath);
    std::printf("nsp   : %s\n", nsp.empty() ? "(unset)" : nsp.c_str());
    util::logLine("agent: nsp=" + nsp);

    if (nsp.empty()) {
        std::printf("没有配置 nsp=，退出\n");
        util::logLine("agent: no nsp configured");
        writeResult("result=no_config");
        util::logClose();
        parkForever();
    }

    datasource::FileDataSource src(nsp);
    if (!src.open("", 0)) {
        std::printf("打开 NSP 失败\n");
        util::logLine("agent: open source failed: " + nsp);
        writeResult("result=open_source_failed");
        util::logClose();
        parkForever();
    }

    const uint64_t total = src.totalSize();
    std::printf("size  : %llu bytes\n\n", (unsigned long long)total);

    installer::HybridNspInstaller inst;
    {
        size_t slash = nsp.find_last_of('/');
        std::string name = (slash == std::string::npos) ? nsp : nsp.substr(slash + 1);
        inst.setSourceFileNameHint(name);
    }

    installer::InstallConfig cfg;
    cfg.buffer_size = 32 * 1024 * 1024;
    cfg.chunk_size = 4 * 1024 * 1024;
    cfg.verify_sha256 = true;
    cfg.install_ticket = true;
    if (storage == "nand") {
        cfg.storage_target = installer::StorageTarget::Nand;
        cfg.storage = NcmStorageId_BuiltInUser;
    } else {
        cfg.storage_target = installer::StorageTarget::SdCard;
        cfg.storage = NcmStorageId_SdCard;
    }

    if (!inst.start(&src, cfg)) {
        std::printf("安装启动失败: %s\n", inst.errorMessage().c_str());
        util::logLine("agent: start failed: " + inst.errorMessage());
        writeResult("result=start_failed error=" + inst.errorMessage());
        src.close();
        util::logClose();
        parkForever();
    }

    installer::InstallState last = installer::InstallState::Idle;
    while (!inst.isFinished()) {
        installer::InstallState st = inst.state();
        if (st != last) {
            std::printf("[%s] %s\n", stateName(st), inst.statusText().c_str());
            util::logLine(std::string("agent: state ") + stateName(st));
            last = st;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(500));
    }

    const bool ok = (inst.state() == installer::InstallState::Completed);
    std::printf("\n[%s] %s\n", stateName(inst.state()), inst.statusText().c_str());
    std::printf("installed=%llu / total=%llu\n",
                (unsigned long long)inst.bytesInstalled(),
                (unsigned long long)inst.totalBytes());
    if (!ok) std::printf("error: %s\n", inst.errorMessage().c_str());
    util::logLine(std::string("agent: done result=") + (ok ? "ok" : "failed"));

    char res[1024];
    std::snprintf(res, sizeof(res),
                  "result=%s\nnsp=%s size=%llu\ninstalled=%llu total=%llu%s%s",
                  ok ? "ok" : "failed", nsp.c_str(), (unsigned long long)total,
                  (unsigned long long)inst.bytesInstalled(),
                  (unsigned long long)inst.totalBytes(),
                  ok ? "" : "\nerror=", ok ? "" : inst.errorMessage().c_str());
    writeResult(res);

    src.close();
    fsdevCommitDevice("sdmc");
    util::logClose();

    std::printf("\n完成，结果见 result.txt\n");
    parkForever();
}
