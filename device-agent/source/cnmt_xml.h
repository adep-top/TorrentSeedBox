#pragma once
// =============================================================================
// CNMT 的 XML 兜底来源
//
// 背景：有些 NSP 的 *.cnmt.nca 头部是用 header_key 做 XTS 加密的（本机实测
// /Volumes/data/nsp 下整库如此）。这种包里 NCA 头不是明文，installer 既读不到
// NCA 头也扫不到 CNMT，最后一步“注册 meta”必然失败——但内容本身是合法的，
// 主机自己有 header_key，装进去能正常启动。
//
// 好在每个 NSP 都额外带一个明文 *.cnmt.xml，字段齐全（Type/Id/Version/
// RequiredSystemVersion/PatchId/各 Content 的 Type/Id/Size/Hash）。这里把它
// 还原成 CNMT 二进制，再交给上游 CnmtParser::parse 走原路，等于给 installer
// 补上第三条 CNMT 来源。
// =============================================================================

#include <cstdint>
#include <string>

#include "installer/cnmt_parser.h"
#include "installer/nsp_header.h"

namespace datasource {
class IDataSource;
}

namespace cnmtxml {

/// 从 NSP 内的 *.cnmt.xml 重建 CNMT 并填入 out。
/// @param src  已打开的数据源（随机读）
/// @param hdr  NSP 头（用来定位 data 区和 entry 偏移）
/// @param out  解析结果，成功后 raw_data 是可直接送 ncm 的 CNMT 缓冲
bool loadFromNsp(datasource::IDataSource* src,
                 const installer::NspHeader& hdr,
                 installer::CnmtData& out);

} // namespace cnmtxml
