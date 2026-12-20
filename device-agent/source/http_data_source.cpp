#include "http_data_source.h"

#include <curl/curl.h>

#include <cctype>
#include <cstdio>
#include <cstring>

#include "utils/log.h"

namespace datasource {

namespace {

// 大小写不敏感的前缀匹配
bool startsWithCI(const std::string& s, const char* prefix) {
    size_t n = std::strlen(prefix);
    if (s.size() < n) return false;
    for (size_t i = 0; i < n; i++) {
        if (std::tolower(static_cast<unsigned char>(s[i])) !=
            std::tolower(static_cast<unsigned char>(prefix[i]))) {
            return false;
        }
    }
    return true;
}

std::string trimCR(const std::string& s) {
    size_t e = s.size();
    while (e > 0 && (s[e - 1] == '\r' || s[e - 1] == '\n' || s[e - 1] == ' ')) e--;
    return s.substr(0, e);
}

} // namespace

HttpDataSource::HttpDataSource(std::string url) : url_(std::move(url)) {}

HttpDataSource::~HttpDataSource() { close(); }

size_t HttpDataSource::onBody(char* ptr, size_t size, size_t nmemb, void* userdata) {
    Sink* s = static_cast<Sink*>(userdata);
    if (!s || !s->buf) return 0;
    const size_t avail = size * nmemb;
    if (s->cancel && s->cancel->load()) return 0;   // 让 libcurl 中止

    size_t room = s->cap - s->got;
    size_t n = (avail < room) ? avail : room;
    if (n > 0) {
        std::memcpy(s->buf + s->got, ptr, n);
        s->got += n;
    }
    // 要的字节已经够了：主动结束传输。服务器还会多送一点，但那点数据不要。
    if (s->got >= s->cap) return 0;
    return avail;
}

size_t HttpDataSource::onHeader(char* ptr, size_t size, size_t nmemb, void* userdata) {
    HttpDataSource* self = static_cast<HttpDataSource*>(userdata);
    const size_t n = size * nmemb;
    if (!self) return n;

    std::string line(ptr, n);
    const std::string low = [&] {
        std::string t = line;
        for (auto& c : t) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        return t;
    }();

    if (startsWithCI(low, "content-length:")) {
        self->hdr_content_length_ =
            std::strtoull(trimCR(line.substr(15)).c_str(), nullptr, 10);
    } else if (startsWithCI(low, "content-range:")) {
        // bytes 0-0/248274506  —— 取斜杠后的总长
        size_t slash = line.find('/');
        if (slash != std::string::npos) {
            self->hdr_range_total_ =
                std::strtoull(trimCR(line.substr(slash + 1)).c_str(), nullptr, 10);
        }
    }
    return n;
}

int httpCodeOf(CURL* c) {
    long code = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &code);
    return static_cast<int>(code);
}

void HttpDataSource::configureCommon() {
    curl_easy_setopt(curl_, CURLOPT_URL, url_.c_str());
    curl_easy_setopt(curl_, CURLOPT_FOLLOWLOCATION, 1L);
    curl_easy_setopt(curl_, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl_, CURLOPT_CONNECTTIMEOUT, 10L);
    // 不设总超时：一个大 chunk 在 2.4G 上本来就要好几秒。
    // 用低速阈值代替——15 秒内低于 8 KiB/s 就判死。
    curl_easy_setopt(curl_, CURLOPT_LOW_SPEED_LIMIT, 8192L);
    curl_easy_setopt(curl_, CURLOPT_LOW_SPEED_TIME, 15L);
    curl_easy_setopt(curl_, CURLOPT_BUFFERSIZE, 256L * 1024L);
    curl_easy_setopt(curl_, CURLOPT_ACCEPT_ENCODING, "identity");
    curl_easy_setopt(curl_, CURLOPT_HEADERFUNCTION, &HttpDataSource::onHeader);
    curl_easy_setopt(curl_, CURLOPT_HEADERDATA, this);
    curl_easy_setopt(curl_, CURLOPT_USERAGENT, "TorrentSeedBox/0.2");
}

bool HttpDataSource::probeSize() {
    hdr_content_length_ = 0;
    hdr_range_total_ = 0;
    curl_easy_setopt(curl_, CURLOPT_NOBODY, 1L);
    curl_easy_setopt(curl_, CURLOPT_RANGE, static_cast<const char*>(nullptr));
    curl_easy_setopt(curl_, CURLOPT_WRITEFUNCTION, static_cast<curl_write_callback>(nullptr));
    CURLcode rc = curl_easy_perform(curl_);
    int code = httpCodeOf(curl_);
    curl_easy_setopt(curl_, CURLOPT_NOBODY, 0L);

    if (rc == CURLE_OK && code == 200 && hdr_content_length_ > 0) {
        size_ = hdr_content_length_;
        util::logLine("http: HEAD ok, size=" + std::to_string(size_));
        return true;
    }

    // 服务器不认 HEAD（或返回别的码），退化成 Range 0-0 看 Content-Range 里的总长。
    util::logLine("http: HEAD unusable (rc=" + std::to_string(static_cast<int>(rc)) +
                  " code=" + std::to_string(code) + "), trying range probe");
    hdr_range_total_ = 0;
    uint8_t one = 0;
    Sink s;
    s.buf = &one;
    s.cap = 1;
    s.cancel = cancel_;
    curl_easy_setopt(curl_, CURLOPT_RANGE, "0-0");
    curl_easy_setopt(curl_, CURLOPT_WRITEFUNCTION, &HttpDataSource::onBody);
    curl_easy_setopt(curl_, CURLOPT_WRITEDATA, &s);
    rc = curl_easy_perform(curl_);
    code = httpCodeOf(curl_);
    last_http_code_ = code;

    if (rc == CURLE_OK && (code == 206 || code == 200) && hdr_range_total_ > 0) {
        size_ = hdr_range_total_;
        util::logLine("http: range probe ok, size=" + std::to_string(size_));
        return true;
    }
    if (rc == CURLE_OK && code == 200 && hdr_content_length_ > 0) {
        // 服务器直接无视 Range 回 200 全量——没法随机读，明确失败
        util::logLine("http: server ignores Range (200 on range request), unsupported");
        last_ = ReadFailureKind::Other;
        return false;
    }
    util::logLine("http: probe failed rc=" + std::to_string(static_cast<int>(rc)) +
                  " code=" + std::to_string(code));
    last_ = (code == 404) ? ReadFailureKind::NotFound404
                          : (rc == CURLE_OPERATION_TIMEDOUT ? ReadFailureKind::Timeout
                                                            : ReadFailureKind::NoResponse);
    return false;
}

bool HttpDataSource::open(const std::string& /*torrent_hash*/, int /*file_index*/) {
    close();
    curl_ = curl_easy_init();
    if (!curl_) {
        util::logLine("http: curl_easy_init failed");
        return false;
    }
    configureCommon();
    util::logLine("http: opening " + url_);
    if (!probeSize()) {
        close();
        return false;
    }
    last_ = ReadFailureKind::None;
    return true;
}

size_t HttpDataSource::read(uint64_t offset, void* buf, size_t size) {
    if (!curl_ || !buf || size == 0) return 0;
    if (cancel_ && cancel_->load()) return 0;
    if (size_ && offset >= size_) return 0;

    if (size_ && offset + size > size_) size = static_cast<size_t>(size_ - offset);

    char range[64];
    std::snprintf(range, sizeof(range), "%llu-%llu",
                  static_cast<unsigned long long>(offset),
                  static_cast<unsigned long long>(offset + size - 1));

    Sink sink;
    sink.buf = static_cast<uint8_t*>(buf);
    sink.cap = size;
    sink.cancel = cancel_;

    configureCommon();
    curl_easy_setopt(curl_, CURLOPT_NOBODY, 0L);
    curl_easy_setopt(curl_, CURLOPT_RANGE, range);
    curl_easy_setopt(curl_, CURLOPT_WRITEFUNCTION, &HttpDataSource::onBody);
    curl_easy_setopt(curl_, CURLOPT_WRITEDATA, &sink);

    CURLcode rc = curl_easy_perform(curl_);
    const int code = httpCodeOf(curl_);
    last_http_code_ = code;

    if (rc != CURLE_OK && !(rc == CURLE_WRITE_ERROR && sink.got == sink.cap)) {
        last_ = (rc == CURLE_OPERATION_TIMEDOUT) ? ReadFailureKind::Timeout
                                                 : ReadFailureKind::NoResponse;
        util::logLine("http: read failed off=" + std::to_string(offset) +
                      " want=" + std::to_string(size) +
                      " got=" + std::to_string(sink.got) +
                      " rc=" + std::to_string(static_cast<int>(rc)) +
                      " code=" + std::to_string(code));
        return sink.got;
    }
    if (code != 206 && code != 200) {
        last_ = (code == 404) ? ReadFailureKind::NotFound404 : ReadFailureKind::Other;
        util::logLine("http: unexpected status " + std::to_string(code) +
                      " off=" + std::to_string(offset));
        return sink.got;
    }

    last_ = ReadFailureKind::None;
    return sink.got;
}

void HttpDataSource::close() {
    if (curl_) {
        curl_easy_cleanup(curl_);
        curl_ = nullptr;
    }
}

} // namespace datasource
