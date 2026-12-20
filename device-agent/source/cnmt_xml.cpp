#include "cnmt_xml.h"

#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

#include "datasource/i_data_source.h"
#include "utils/log.h"

namespace cnmtxml {
namespace {

constexpr size_t kMaxXmlSize = 1u << 20;   // 正常只有 1~2 KB，防呆上限
constexpr size_t kKvBuf      = 256;

bool readRange(datasource::IDataSource* src, uint64_t off, std::vector<uint8_t>& out, size_t size) {
    out.resize(size);
    size_t done = 0;
    while (done < size) {
        const size_t chunk = size - done;
        const size_t got = src->read(off + done, out.data() + done, chunk);
        if (got == 0) return false;
        done += got;
    }
    return true;
}

// 取 <tag>value</tag>，从 from 开始找；endpos 回传闭合标签之后的位置
bool tagValue(const std::string& s, size_t from, const char* tag,
              std::string& val, size_t* endpos = nullptr) {
    const std::string open  = std::string("<") + tag + ">";
    const std::string close = std::string("</") + tag + ">";
    const size_t b = s.find(open, from);
    if (b == std::string::npos) return false;
    const size_t vb = b + open.size();
    const size_t e = s.find(close, vb);
    if (e == std::string::npos) return false;
    val.assign(s, vb, e - vb);
    if (endpos) *endpos = e + close.size();
    return true;
}

std::string trim(const std::string& s) {
    size_t b = s.find_first_not_of(" \t\r\n");
    if (b == std::string::npos) return "";
    size_t e = s.find_last_not_of(" \t\r\n");
    return s.substr(b, e - b + 1);
}

uint64_t parseU64(const std::string& text, bool* ok = nullptr) {
    std::string s = trim(text);
    if (ok) *ok = false;
    if (s.empty()) return 0;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 0);  // 自动认 0x 前缀
    if (end == s.c_str()) return 0;
    if (ok) *ok = true;
    return static_cast<uint64_t>(v);
}

// meta 类型名 → CNMT byte
uint8_t metaTypeFromName(const std::string& name) {
    if (name == "SystemProgram")            return 0x01;
    if (name == "SystemData")               return 0x02;
    if (name == "SystemUpdate")             return 0x03;
    if (name == "BootImagePackage")         return 0x04;
    if (name == "BootImagePackageSafe")     return 0x05;
    if (name == "Application")              return 0x80;
    if (name == "Patch")                    return 0x81;
    if (name == "AddOnContent")             return 0x82;
    if (name == "Delta")                    return 0x83;
    return 0;
}

// 内容类型名 → NcmContentType 的原始值（0=Program … 5=DeltaFragment、6=Meta）
int contentTypeFromName(const std::string& name) {
    if (name == "Program")          return 0;
    if (name == "Data")             return 1;
    if (name == "Control")          return 2;
    if (name == "HtmlDocument")     return 3;
    if (name == "LegalInformation") return 4;
    if (name == "DeltaFragment")    return 5;
    if (name == "Meta")             return 6;
    return -1;
}

bool hexToBytes(const std::string& text, uint8_t* out, size_t n) {
    std::string s = trim(text);
    if (s.size() < n * 2) return false;
    auto nib = [](char c) -> int {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    };
    for (size_t i = 0; i < n; ++i) {
        const int hi = nib(s[i * 2]);
        const int lo = nib(s[i * 2 + 1]);
        if (hi < 0 || lo < 0) return false;
        out[i] = static_cast<uint8_t>((hi << 4) | lo);
    }
    return true;
}

struct XmlContent {
    uint8_t  hash[32];
    uint8_t  id[16];
    uint64_t size;
    int      type;     // NcmContentType 原始值
    uint8_t  id_offset;
};

void putU16(std::vector<uint8_t>& b, size_t off, uint16_t v) {
    b[off] = static_cast<uint8_t>(v & 0xFF);
    b[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFF);
}

void putU32(std::vector<uint8_t>& b, size_t off, uint32_t v) {
    for (int i = 0; i < 4; ++i) b[off + i] = static_cast<uint8_t>((v >> (8 * i)) & 0xFF);
}

void putU64(std::vector<uint8_t>& b, size_t off, uint64_t v) {
    for (int i = 0; i < 8; ++i) b[off + i] = static_cast<uint8_t>((v >> (8 * i)) & 0xFF);
}

void putU48(std::vector<uint8_t>& b, size_t off, uint64_t v) {
    for (int i = 0; i < 6; ++i) b[off + i] = static_cast<uint8_t>((v >> (8 * i)) & 0xFF);
}

} // namespace

bool loadFromNsp(datasource::IDataSource* src,
                 const installer::NspHeader& hdr,
                 installer::CnmtData& out) {
    if (!src) return false;

    // 1) 找 *.cnmt.xml
    const installer::NspFileEntry* xml_entry = nullptr;
    for (const auto& e : hdr.entries()) {
        std::string name = e.name;
        for (char& c : name) c = static_cast<char>(::tolower(static_cast<unsigned char>(c)));
        if (name.size() > 9 && name.compare(name.size() - 9, 9, ".cnmt.xml") == 0) {
            xml_entry = &e;
            break;
        }
    }
    if (!xml_entry) {
        util::logLine("cnmtxml: no .cnmt.xml in package");
        return false;
    }
    if (xml_entry->size == 0 || xml_entry->size > kMaxXmlSize) {
        util::logLine("cnmtxml: xml entry size looks wrong: " + std::to_string(xml_entry->size));
        return false;
    }

    std::vector<uint8_t> raw;
    const uint64_t abs_off = hdr.dataRegionOffset() + xml_entry->offset;
    if (!readRange(src, abs_off, raw, static_cast<size_t>(xml_entry->size))) {
        util::logLine("cnmtxml: read xml failed at offset " + std::to_string(abs_off));
        return false;
    }
    const std::string xml(reinterpret_cast<const char*>(raw.data()), raw.size());

    // 2) 顶层字段
    size_t cm = xml.find("<ContentMeta>");
    if (cm == std::string::npos) {
        util::logLine("cnmtxml: <ContentMeta> not found");
        return false;
    }
    const size_t first_content = xml.find("<Content>", cm);

    std::string type_name, id_text, ver_text, rdsv_text, patch_id_text, rsv_text, attrs_text;
    if (!tagValue(xml, cm, "Type", type_name)) {
        util::logLine("cnmtxml: meta Type missing");
        return false;
    }
    tagValue(xml, cm, "Id", id_text);
    tagValue(xml, cm, "Version", ver_text);
    tagValue(xml, cm, "RequiredDownloadSystemVersion", rdsv_text);
    tagValue(xml, cm, "PatchId", patch_id_text);
    tagValue(xml, cm, "RequiredSystemVersion", rsv_text);
    tagValue(xml, cm, "Attributes", attrs_text);

    const uint8_t meta_type = metaTypeFromName(trim(type_name));
    if (meta_type == 0) {
        util::logLine("cnmtxml: unknown meta type '" + trim(type_name) + "'");
        return false;
    }

    bool ok_id = false;
    const uint64_t title_id = parseU64(id_text, &ok_id);
    if (!ok_id || title_id == 0) {
        util::logLine("cnmtxml: bad meta Id '" + trim(id_text) + "'");
        return false;
    }
    const uint32_t version = static_cast<uint32_t>(parseU64(ver_text));
    const uint32_t req_dl_sys = static_cast<uint32_t>(parseU64(rdsv_text));
    const uint32_t req_sys = static_cast<uint32_t>(parseU64(rsv_text));

    // 3) 逐个 <Content> 块
    std::vector<XmlContent> contents;
    size_t pos = (first_content == std::string::npos) ? std::string::npos : first_content;
    while (pos != std::string::npos && pos < xml.size()) {
        const size_t block_end = xml.find("</Content>", pos);
        if (block_end == std::string::npos) break;
        const size_t next = xml.find("<Content>", block_end);

        std::string c_type, c_id, c_size, c_hash, c_off;
        tagValue(xml, pos, "Type", c_type);
        tagValue(xml, pos, "Id", c_id);
        tagValue(xml, pos, "Size", c_size);
        tagValue(xml, pos, "Hash", c_hash);
        tagValue(xml, pos, "IdOffset", c_off);

        const int t = contentTypeFromName(trim(c_type));
        if (t >= 0 && t != 6) {   // Meta 项由 installer 从 NSP 头单独补
            XmlContent c{};
            if (hexToBytes(c_hash, c.hash, 32) && hexToBytes(c_id, c.id, 16)) {
                c.size = parseU64(c_size);
                c.type = t;
                c.id_offset = static_cast<uint8_t>(parseU64(c_off));
                contents.push_back(c);
            } else {
                util::logLine("cnmtxml: content entry malformed ("
                              + trim(c_type) + " " + trim(c_id) + ")");
            }
        }
        pos = next;
    }

    if (contents.empty()) {
        util::logLine("cnmtxml: no usable content entries");
        return false;
    }

    // 4) 拼 CNMT 二进制：0x20 头 + 扩展头 + 内容表
    size_t ext_size = 0;
    if (meta_type == 0x80 || meta_type == 0x81) ext_size = 0x10;      // Application / Patch
    else if (meta_type == 0x82) ext_size = 0x10;                       // AddOnContent
    const size_t total = 0x20 + ext_size + contents.size() * 0x38;

    std::vector<uint8_t> buf(total, 0);
    putU64(buf, 0x00, title_id);
    putU32(buf, 0x08, version);
    buf[0x0C] = meta_type;
    buf[0x0D] = 0;
    putU16(buf, 0x0E, static_cast<uint16_t>(ext_size));
    putU16(buf, 0x10, static_cast<uint16_t>(contents.size()));
    putU16(buf, 0x12, 0);
    buf[0x14] = static_cast<uint8_t>(parseU64(attrs_text));
    putU32(buf, 0x18, req_dl_sys);

    if (ext_size == 0x10) {
        uint64_t patch_id = parseU64(patch_id_text);
        if (patch_id == 0) {
            if (meta_type == 0x80) patch_id = title_id | 0x800ULL;
            else if (meta_type == 0x81) patch_id = title_id;
            else patch_id = title_id;
        }
        putU64(buf, 0x20, patch_id);
        putU32(buf, 0x28, req_sys);   // installer 会把 0x80/0x81 的这个字段清零
        putU32(buf, 0x2C, 0);
    }

    size_t off = 0x20 + ext_size;
    for (const auto& c : contents) {
        std::memcpy(buf.data() + off + 0x00, c.hash, 32);
        std::memcpy(buf.data() + off + 0x20, c.id, 16);
        putU48(buf, off + 0x30, c.size);
        buf[off + 0x36] = static_cast<uint8_t>(c.type);
        buf[off + 0x37] = c.id_offset;
        off += 0x38;
    }

    // 5) 交回上游解析器，保证后续组装路径完全一致
    if (!installer::CnmtParser::parse(buf.data(), buf.size(), out)) {
        util::logLine("cnmtxml: rebuilt CNMT failed upstream parse");
        return false;
    }

    util::logLine("cnmtxml: rebuilt CNMT from xml, type=0x"
                  + std::to_string(meta_type) + " contents="
                  + std::to_string(contents.size()) + " bytes="
                  + std::to_string(buf.size()));
    return true;
}

} // namespace cnmtxml
