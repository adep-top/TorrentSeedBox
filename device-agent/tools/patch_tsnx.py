#!/usr/bin/env python3
"""把 TorrentShopNX 的安装核心改造成可无 UI 编译的版本。

上游 hybrid_nsp_installer.cpp 直接依赖 borealis（UI 框架），我们只要它的安装逻辑。
这里只做三处最小改动，其余源码原样编译，方便以后跟上游同步：

1. 去掉 `../ui/CompanionInstallDialog.hpp`（只用于弹 ModKit 提示框）
2. 去掉 `<borealis.hpp>`
3. 把 `brls::sync([game_sdk, console_sdk]{ ui::showModKitOfferDialog(...); })`
   换成一行日志——headless 没有 UI，提示只能落日志。
4. 在 meta 注册阶段补一条 CNMT 来源：有些 NSP 的 *.cnmt.nca 头部是用
   header_key 做 XTS 加密的（实测 /Volumes/data/nsp 整库如此），NCA 头不是
   明文，前两条 CNMT 路径都读不到；这里改成从明文 *.cnmt.xml 重建。
   实现见 ../source/cnmt_xml.cpp。

用法：patch_tsnx.py <__tsnx 目录>
"""
import re
import sys
from pathlib import Path

KEEP_FILES = {"hybrid_nsp_installer.cpp"}
DROP_INCLUDES = (
    '#include "../ui/CompanionInstallDialog.hpp"',
    "#include <borealis.hpp>",
)


def patch_hybrid(text: str) -> str:
    for line in DROP_INCLUDES:
        text = text.replace(line + "\n", "")
        text = text.replace(line, "")

    # brls::sync 的 lambda 体里调用 UI 弹窗，headless 直接落日志
    pattern = re.compile(
        r"brls::sync\(\[game_sdk, console_sdk\]\(\)\s*\{.*?\n\s*\}\);",
        re.S,
    )
    replacement = (
        'util::logLine("hybrid: modkit warning skipped (headless build)");'
    )
    text, n = pattern.subn(replacement, text)
    if n != 1:
        print(f"[patch] 警告：brls::sync 替换了 {n} 处（预期 1 处）", file=sys.stderr)

    text = patch_cnmt_xml_fallback(text)
    return text


XML_FALLBACK = """    // [tseed] 第三条路：*_cnmt.nca 的 NCA 头若被 header_key 加密，
    // 上面两条路径都拿不到 CNMT（扫不到 NCA 头也扫不到 CNMT 明文）。
    // 这类包内带的明文 *.cnmt.xml 字段齐全，可据此重建 CNMT。
    if (!cnmt_ready) {
        if (cnmtxml::loadFromNsp(source_, nsp_header_, cnmt)) {
            cnmt_ready = true;
            util::logLine("hybrid: CNMT rebuilt from .cnmt.xml OK");
        } else {
            util::logLine("hybrid: CNMT xml fallback failed");
        }
    }
"""


def patch_cnmt_xml_fallback(text: str) -> str:
    """在 meta 注册阶段插入 xml 兜底，并补 include。"""
    if "cnmtxml::loadFromNsp" in text:
        return text

    # include 必须落在 namespace installer 之外（文件顶部 include 区之后）
    anchor = "namespace installer {"
    if anchor not in text:
        print("[patch] 警告：找不到 namespace installer，跳过 xml 兜底", file=sys.stderr)
        return text
    text = text.replace(anchor, '#include "cnmt_xml.h"\n\n' + anchor, 1)

    pattern = re.compile(r"\n    if \(!cnmt_ready\) \{\n        // Without the CNMT")
    text, n = pattern.subn("\n" + XML_FALLBACK + "\n    if (!cnmt_ready) {\n        // Without the CNMT", text)
    if n != 1:
        print(f"[patch] 警告：CNMT 失败分支定位到 {n} 处（预期 1 处）", file=sys.stderr)
    return text


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "__tsnx")
    target = root / "hybrid_nsp_installer.cpp"
    if not target.is_file():
        print(f"[patch] 找不到 {target}", file=sys.stderr)
        return 1
    original = target.read_text(encoding="utf-8", errors="ignore")
    patched = patch_hybrid(original)
    if "borealis" in patched:
        print("[patch] 仍残留 borealis 引用，编译可能失败", file=sys.stderr)
    target.write_text(patched, encoding="utf-8")
    print(f"[patch] {target} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
