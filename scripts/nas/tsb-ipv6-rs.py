#!/usr/bin/env python3
"""NAS 有线口（eth0）周期性 Router Solicitation 守护。

背景：NAS 上 Docker 开启了 IPv6 forwarding（net.ipv6.conf.*.forwarding=1），
内核只有在 accept_ra=2 时才会被动接收路由器 RA；NetworkManager 激活后
会把它留在 accept_ra=0，导致路由器重启 / 运营商前缀变化后，有线口收不到
新的 RA，固定后缀地址（ipv6.token=::234）停留在旧前缀上不再更新。
（2026-12-19 路由器整机重启演练实测：路由器 odhcpd 不会周期性组播 RA 到
有线口，只有主机发 RS 才回应；NetworkManager 重新激活时内核发 RS 才会拿到
RA。）

本脚本由 systemd timer 以 root 每 2 分钟运行一次：
  1. 确保 net.ipv6.conf.<iface>.accept_ra = 2；
  2. 在 <iface> 上发送一个 ICMPv6 Router Solicitation。
路由器随即回应 RA，内核据此刷新地址生命周期、学习新前缀（SLAAC +
ipv6.token=::234 自动生成 <新前缀>::234）并淘汰旧前缀地址。
"""
import os
import pathlib
import socket
import struct
import sys

IFACE = os.environ.get("TSB_IFACE", "eth0")  # 改成你自己的有线网卡名
SYS = pathlib.Path("/proc/sys/net/ipv6/conf") / IFACE


def main() -> int:
    if not (SYS / "accept_ra").exists():
        print(f"{IFACE} not present, skip", flush=True)
        return 0
    try:
        if (SYS / "accept_ra").read_text().strip() != "2":
            (SYS / "accept_ra").write_text("2\n")
            print("accept_ra -> 2", flush=True)
    except OSError as exc:
        print(f"warn: set accept_ra failed: {exc}", flush=True)

    try:
        idx = socket.if_nametoindex(IFACE)
        mac_hex = pathlib.Path(f"/sys/class/net/{IFACE}/address").read_text().strip()
        mac = bytes.fromhex(mac_hex.replace(":", ""))
    except (OSError, ValueError) as exc:
        print(f"error: cannot resolve {IFACE}: {exc}", flush=True)
        return 1

    # ICMPv6 Router Solicitation (type 133) + Source Link-Layer Address option
    rs = struct.pack("!BBHI", 133, 0, 0, 0) + struct.pack("!BB", 1, 1) + mac
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, idx)
        sock.sendto(rs, ("ff02::2", 0, 0, idx))
        sock.close()
    except OSError as exc:
        print(f"error: send RS failed: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())