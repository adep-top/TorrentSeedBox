#!/usr/bin/env python3
"""把 main.nso + main.npdm 打成 exefs.nsp（PFS0）。

PFS0 布局（Atmosphère 实际要求，踩过坑）：
  'PFS0' | u32 count | u32 stringTableSize | u32 0
  count × {u64 offset, u64 size, u32 nameoff, u32 0}   ← 每条 24 字节
  名字表（NUL 结尾拼接）
  数据区（每个文件按 0x20 对齐）
"""
import struct, sys, hashlib, os


def parse(path):
    d = open(path, 'rb').read()
    assert d[:4] == b'PFS0', 'not PFS0'
    count, stsize = struct.unpack('<II', d[4:12])
    ns = 16 + 24 * count
    names = d[ns:ns + stsize]
    ds = ns + stsize
    out = []
    for i in range(count):
        o, sz, no, _ = struct.unpack('<QQII', d[16 + i * 24:16 + i * 24 + 24])
        nm = names[no:names.index(b'\0', no)].decode()
        out.append((nm, d[ds + o:ds + o + sz]))
    return out


def build(files):
    names = b''.join(n.encode() + b'\0' for n, _ in files)
    entries = b''
    body = b''
    off = 0
    no = 0
    for n, c in files:
        entries += struct.pack('<QQII', off, len(c), no, 0)
        no += len(n) + 1
        pad = (0x20 - len(c) % 0x20) % 0x20
        body += c + b'\0' * pad
        off += len(c) + pad
    return b'PFS0' + struct.pack('<III', len(files), len(names), 0) + entries + names + body


if __name__ == '__main__':
    # 用法: pack_nsp.py <main.nso> <模板.nsp> <输出.nsp>
    nso_path, tmpl, out = sys.argv[1], sys.argv[2], sys.argv[3]
    npdm = dict(parse(tmpl))['main.npdm']
    data = build([('main.npdm', npdm), ('main', open(nso_path, 'rb').read())])
    open(out, 'wb').write(data)
    print('%s  %d B  sha1 %s' % (out, len(data), hashlib.sha1(data).hexdigest()))
    for n, b in parse(out):
        print('  %-12s %8d B  %s' % (n, len(b), hashlib.sha1(b).hexdigest()[:16]))
