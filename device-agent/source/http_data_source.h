// HTTP 数据源：用 Range 请求随机读远端 NSP。
//
// 为什么用 Range 而不是顺序流：安装器的 Collector 是按 offset 拉数据的
// （IDataSource::read(offset, buf, size)），且 phase 1 会先探测头部、phase 5 可能
// 回读已装内容。Range 让这个接口在任何 offset 上都能工作，顺序拉的时候又因为
// keep-alive 复用了同一条 TCP 连接，所以既不牺牲兼容性也不牺牲吞吐。
#pragma once

#include <atomic>
#include <cstdint>
#include <string>

#include "i_data_source.h"

typedef void CURL;

namespace datasource {

class HttpDataSource : public IDataSource {
public:
    explicit HttpDataSource(std::string url);
    ~HttpDataSource() override;

    bool open(const std::string& torrent_hash, int file_index) override;
    size_t read(uint64_t offset, void* buf, size_t size) override;
    uint64_t totalSize() const override { return size_; }
    bool isAvailable() const override { return curl_ != nullptr; }
    SourceType type() const override { return SourceType::Remote; }
    void close() override;

    void setCancelFlag(const std::atomic<bool>* flag) override { cancel_ = flag; }
    ReadFailureKind lastReadFailure() const override { return last_; }

    const std::string& url() const { return url_; }

private:
    // 一次请求的统计/落地目标，给 libcurl 的回调共享。
    struct Sink {
        uint8_t* buf = nullptr;
        size_t cap = 0;
        size_t got = 0;
        const std::atomic<bool>* cancel = nullptr;
    };

    static size_t onBody(char* ptr, size_t size, size_t nmemb, void* userdata);
    static size_t onHeader(char* ptr, size_t size, size_t nmemb, void* userdata);

    bool probeSize();                 // HEAD 取总长；不支持 HEAD 就退化成 Range 0-0
    void configureCommon();           // 每次 perform 前都要设的那批选项

    std::string url_;
    CURL* curl_ = nullptr;
    uint64_t size_ = 0;
    ReadFailureKind last_ = ReadFailureKind::None;
    const std::atomic<bool>* cancel_ = nullptr;

    // 头部回调攒下来的信息
    uint64_t hdr_content_length_ = 0;
    uint64_t hdr_range_total_ = 0;
    int last_http_code_ = 0;
};

} // namespace datasource
