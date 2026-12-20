// =============================================================================
// TorrentSeedBox 设备端 Agent（headless）
//
// 目标：把 Web 端下发的 NSP 装进 Switch，出现在主页。无 UI，靠 log.txt / result.txt 判读。
// 安装核心复用 TorrentShopNX 的 installer（placeholder → 写 → register → cnmt → ns），
// 这条链路已在 23.0.1 上真机验证：装完 home 出图标、能进游戏、退出不崩。
//
// 配置：sdmc:/switch/agent/config.ini
//   url=http://host:port/x.nsp   远端 NSP（HTTP Range，边下边装）——优先
//   nsp=/switch/agent/test.nsp   本地已存在的 NSP（第二优先）
//   storage=sd | nand
// 两者都没写时，自动取 sdmc:/switch/agent/ 下第一个 .nsp。
// =============================================================================

#include <switch.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <memory>
#include <string>
#include <atomic>
#include <chrono>
#include <thread>

#include <curl/curl.h>

#include "datasource/file_data_source.h"
#include "http_data_source.h"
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

// 给安装器一个“源文件名”提示（上游用它判断扩展名 / 显示）。
static std::string baseName(const std::string& pathOrUrl) {
    std::string s = pathOrUrl;
    size_t q = s.find_first_of("?#");
    if (q != std::string::npos) s = s.substr(0, q);
    size_t slash = s.find_last_of('/');
    return (slash == std::string::npos) ? s : s.substr(slash + 1);
}

int main(int argc, char** argv) {
    // 结束后不退出，见 parkForever() 的说明。

    consoleInit(NULL);
    util::logInit();

    std::printf("TorrentSeedBox Agent 0.2\n");
    util::logLine("agent: start");

    std::string nsp = cfgGet(kCfgPath, "nsp");
    std::string url = cfgGet(kCfgPath, "url");
    std::string storage = cfgGet(kCfgPath, "storage");

    // 命令行给了参数就当作“源”看待：http(s) 走网络，其余当本地路径。
    if (argc > 1 && argv[1] && argv[1][0]) {
        std::string a = argv[1];
        if (a.rfind("http://", 0) == 0 || a.rfind("https://", 0) == 0) {
            url = a;
            nsp.clear();
        } else {
            nsp = a;
            url.clear();
        }
    }

    if (url.empty() && nsp.empty()) {
        std::string err;
        nsp = findFirstNsp("sdmc:/switch/agent", err);
        if (!nsp.empty()) util::logLine("agent: auto-picked " + nsp);
    }

    std::printf("config: %s\n", kCfgPath);
    std::printf("url   : %s\n", url.empty() ? "(unset)" : url.c_str());
    std::printf("nsp   : %s\n", nsp.empty() ? "(unset)" : nsp.c_str());
    util::logLine("agent: url=" + (url.empty() ? std::string("(none)") : url));
    util::logLine("agent: nsp=" + (nsp.empty() ? std::string("(none)") : nsp));

    if (url.empty() && nsp.empty()) {
        std::printf("没有配置 url= / nsp=，退出\n");
        util::logLine("agent: no source configured");
        writeResult("result=no_config");
        util::logClose();
        parkForever();
    }

    const bool useHttp = !url.empty();
    const std::string sourceDesc = useHttp ? url : nsp;

    std::unique_ptr<datasource::IDataSource> src;
    if (useHttp) {
        // libcurl 要 socket；这一步不成就别往下走，否则 curl 里只会看到一堆莫名 EIO。
        Result sret = socketInitializeDefault();
        if (R_FAILED(sret)) {
            util::logLine("agent: socketInitializeDefault failed rc=" + std::to_string(sret));
        } else {
            util::logLine("agent: socket ready");
        }
        curl_global_init(CURL_GLOBAL_DEFAULT);
        src.reset(new datasource::HttpDataSource(url));
        util::logLine("agent: source=http");
    } else {
        src.reset(new datasource::FileDataSource(nsp));
        util::logLine("agent: source=file");
    }

    if (!src->open("", 0)) {
        std::printf("打开数据源失败\n");
        util::logLine("agent: open source failed: " + sourceDesc);
        writeResult("result=open_source_failed\nsource=" + sourceDesc);
        util::logClose();
        parkForever();
    }

    const uint64_t total = src->totalSize();
    std::printf("size  : %llu bytes\n\n", (unsigned long long)total);
    util::logLine("agent: total=" + std::to_string(total));

    installer::HybridNspInstaller inst;
    inst.setSourceFileNameHint(baseName(sourceDesc));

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

    if (!inst.start(src.get(), cfg)) {
        std::printf("安装启动失败: %s\n", inst.errorMessage().c_str());
        util::logLine("agent: start failed: " + inst.errorMessage());
        writeResult("result=start_failed error=" + inst.errorMessage());
        src->close();
        util::logClose();
        parkForever();
    }

    installer::InstallState last = installer::InstallState::Idle;
    auto t0 = std::chrono::steady_clock::now();
    while (!inst.isFinished()) {
        installer::InstallState st = inst.state();
        if (st != last) {
            std::printf("[%s] %s\n", stateName(st), inst.statusText().c_str());
            util::logLine(std::string("agent: state ") + stateName(st));
            last = st;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(500));
    }
    const double secs = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - t0).count();
    const double mibps = (secs > 0) ? (static_cast<double>(inst.bytesInstalled()) / 1048576.0) / secs : 0.0;

    const bool ok = (inst.state() == installer::InstallState::Completed);
    std::printf("\n[%s] %s\n", stateName(inst.state()), inst.statusText().c_str());
    std::printf("installed=%llu / total=%llu\n",
                (unsigned long long)inst.bytesInstalled(),
                (unsigned long long)inst.totalBytes());
    std::printf("elapsed=%.1fs  avg=%.2f MiB/s\n", secs, mibps);
    if (!ok) std::printf("error: %s\n", inst.errorMessage().c_str());
    util::logLine("agent: elapsed_secs=" + std::to_string(static_cast<int>(secs)) +
                  " avg_mibps=" + std::to_string(mibps));
    util::logLine(std::string("agent: done result=") + (ok ? "ok" : "failed"));

    char res[2048];
    std::snprintf(res, sizeof(res),
                  "result=%s\nsource=%s\nsize=%llu\ninstalled=%llu total=%llu\nelapsed=%.1fs avg=%.2fMiB/s%s%s",
                  ok ? "ok" : "failed", sourceDesc.c_str(),
                  (unsigned long long)total,
                  (unsigned long long)inst.bytesInstalled(),
                  (unsigned long long)inst.totalBytes(),
                  secs, mibps,
                  ok ? "" : "\nerror=", ok ? "" : inst.errorMessage().c_str());
    writeResult(res);

    src->close();
    if (useHttp) curl_global_cleanup();
    fsdevCommitDevice("sdmc");
    util::logClose();

    std::printf("\n完成，结果见 result.txt\n");
    parkForever();
}
