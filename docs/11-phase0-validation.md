# 11 Phase 0 实测验证清单

> 目的：在不写任何平台/业务代码的前提下，用家里 NAS、阿里云服务器和现成工具把架构所依赖的关键假设测出来，用数据确定 Phase 1 参数；不通过不进入编码。
>
> 原则：只读检查优先；临时端口测试用后关闭安全组/防火墙放行；不在命令、文档、仓库里写密码、token、私钥（凭据只走环境变量、SSH 配置或 `~/.config` 引用）。

## 一、需要采集的信息

| 类别 | 项目 | 获取方式 |
| --- | --- | --- |
| 阿里云 | 实例规格（CPU/内存/系统盘/数据盘剩余）、地域、公网 IP、带宽计费方式与峰值、月流量/单价、安全组现有规则、域名解析与备案状态 | 阿里云控制台 + `free -m`、`df -h`、`nproc` |
| 家宽 | 下行/上行实测、是否有公网 IPv6、前缀长度与稳定性、光猫/路由器是否可配置 IPv6 防火墙端口放行 | 路由器管理页 + 测速 |
| NAS | 型号、架构（`uname -m`）、内存、磁盘剩余、文件系统（ext4/btrfs/ZFS）、Docker 与 compose 版本、cgroup 版本、存储驱动、buildx 可用性 | `uname -a`、`free -h`、`df -h`、`docker version`、`docker info` |
| Hub 基线 | 阿里云当前已占内存/磁盘；docker 运行前后 `free -m`、`docker stats` | `free -m`、`df -h` |
| 出网 | NAS 访问 `raw.githubusercontent.com`、Docker Hub/镜像加速是否可用 | `curl -I`、`docker pull` |

## 二、阿里云与家宽带宽测试

> 方向说明：**阿里云出方向**（阿里云 → 公网客户端）是客户端经 Hub 下载、BT 中转上传的瓶颈与计费点，最需要关注；阿里云入方向通常是 NAS → 阿里云回传。测试时务必标明方向。

### 1. 阿里云出/入方向（外部客户端测）

在阿里云服务器上（临时，测完停止）：

```bash
# 安装 iperf3（若未安装），临时放行安全组 5201/tcp，仅对测试来源 IP 开放
iperf3 -s -p 5201
```

在外部网络（如手机热点下的 Mac，或另一台公网主机）执行：

```bash
# 默认：客户端 → 阿里云（测阿里云入方向）
iperf3 -c <阿里云公网IP> -p 5201 -t 10

# -R：阿里云 → 客户端（测阿里云出方向，最关键）
iperf3 -c <阿里云公网IP> -p 5201 -t 10 -R
```

- 若无法安装 iperf3：可在阿里云放一个 100MB–1GB 临时文件用 `python3 -m http.server` 或 nginx 暴露，外部 `curl -o /dev/null -w '%{speed_download}\n'` 测下载（阿里云出方向）；或在阿里云用 `speedtest-cli` 记录上下行。
- 记录：阿里云下行（入方向）、上行（出方向）Mbps、延迟；测完关闭 5201 安全组并停止服务。

### 2. 家宽上行（NAS → 阿里云方向）

在阿里云运行 `iperf3 -s -p 5201`，在 NAS（或同 LAN 电脑）执行：

```bash
# 默认：NAS → 阿里云（家宽上行 + 阿里云入方向）
iperf3 -c <阿里云公网IP> -p 5201 -t 10

# -R：阿里云 → NAS（家宽下行）
iperf3 -c <阿里云公网IP> -p 5201 -t 10 -R
```

- 无 iperf3 时用 NAS 上的测速工具或从 NAS 向阿里云临时 HTTP 上传 100MB 测速。
- 记录家宽上行/下行 Mbps；上行决定做种与分享能力上限。

## 三、IPv6 入站测试（关键门槛）

在 NAS 上确认地址与 Docker 能力：

```bash
ip -6 addr show scope global
ip -6 route show default
```

1. **记录全局 IPv6 地址与前缀**（例如 `2001:db8:xxxx:.../64`），观察 30–60 分钟（有条件观察 24 小时）前缀是否变化。
2. **路由器/光猫防火墙**：给 NAS 的 IPv6 地址放行 `6881/tcp`、`6881/udp`、`18080/tcp`（测试用），如设备不支持按端口放行则记录为阻塞项。
3. **NAS 临时 HTTP 监听**：
   ```bash
   python3 -m http.server 18080 --bind ::
   ```
   从外部 IPv6 网络（如手机开热点 / 另一台有 IPv6 的主机）测试：
   ```bash
   curl -6 -m 5 -v "http://[<NAS全局IPv6>]:18080/"
   ```
4. **Docker 端口发布测试**：
   ```bash
   docker run --rm -d --name adep-v6test -p '[::]:18080:80' nginx:alpine
   ```
   外部再次 `curl -6 "http://[<NAS全局IPv6>]:18080/"`；成功后删除容器：
   ```bash
   docker rm -f adep-v6test
   ```
   - 若 `-p '[::]:18080:80'` 失败或不监听 IPv6：记录「NAS Docker 不支持 IPv6 发布」→ `ipv6_direct` 关闭，后续由独立宿主监听/relay 方案替代或仅走中转。
5. **BT 端口连通性**（临时）：
   - 若 NAS 上有现成 BT 客户端镜像（如 qBittorrent/Transmission），临时监听 6881 后，从外部 IPv6 主机测试 `nc -6 -vz <NAS IPv6> 6881`；
   - 目前无客户端时，记录「待 Phase 1 用 Service 6881 实测」并预留该验收项。
6. **结论**：外部 IPv6 能访问 18080 且 Docker 能 `[::]` 发布 → IPv6 直连有条件启用；否则关闭直连，依赖 BT TCP 中转与出站做种。

> 注意：不要长期保持测试 HTTP 服务暴露；测完关闭端口放行与进程。

## 四、NAS Docker / buildx / 磁盘能力

```bash
uname -m
docker version
docker info --format 'Cgroup={{.CgroupVersion}} Driver={{.Driver}}'
docker buildx version
df -h /vol1   # 实际挂载路径按 NAS 调整（本次实测为 /vol1）
free -h
```

构建冒烟测试（在 NAS 临时目录，测完删除）：

```bash
mkdir -p /tmp/adep-buildtest && cd /tmp/adep-buildtest
cat > Dockerfile <<'EOF'
FROM alpine:3.19
RUN echo ok > /ok
CMD ["sh", "-c", "cat /ok && sleep 5"]
EOF
time docker buildx build --load -t adep-buildtest:local .
docker run --rm adep-buildtest:local
cd / && rm -rf /tmp/adep-buildtest && docker rmi adep-buildtest:local
```

- 测 Docker 数据网络与卷挂载（可选）：
  ```bash
  docker network create adep-test-net
  docker run --rm --network adep-test-net -v /vol1/adep-test:/data alpine sh -c 'echo ok > /data/t && cat /data/t'
  docker network rm adep-test-net && rm -rf /vol1/adep-test
  ```
- 同时检查NAS 是否能拉取 Python/libtorrent 基础镜像或访问 Docker Hub/镜像加速；记录构建耗时（告警线：单次空镜像构建 > 2 分钟或本机架构 buildx 失败视为需要先修复；本次实测 NAS 为 amd64）。
- 检查 ext4/xfs 是否启用 project quota / 是否为 btrfs/zfs（Phase 2 用，仅记录）。

## 五、Hub 轻量与域名/端口检查

在阿里云上：

```bash
free -m
df -h
ss -lntup | grep -E ':(80|443|16881)\b' || true
```

- 记录阿里云可用内存与磁盘；若已运行现有 adep 实例，记录 `docker stats --no-stream` 的内存占用；空载 Hub 目标控制在可用内存内（若可用内存 < 1 GB，记录为需升配/精简）。
- 检查域名 A 记录解析到阿里云、HTTPS 证书可用条件；安全组确认 80/443 入站、16881/tcp 仅测试期按需放行、22 限制来源。
- 可选：用现成 adep（如有）在阿里云短暂启动，观察基线内存/磁盘，测完停止。

## 六、临时反向隧道路径验证（可选但推荐）

不改造 adep 前，用 SSH 反向隧道或 frp 模拟「NAS → 阿里云 → 公网客户端」的 HTTP 与 TCP 路径，验证端到端带宽与延迟：

- 示例（SSH 反向转发，需已配置免密/SSH 配置，且阿里云 `GatewayPorts` 允许或经 nginx 转发；仅测试用）：
  ```bash
  # NAS 上把本地 18080 映射到阿里云 18080（具体按 SSH 服务器配置调整）
  ssh -N -R 18080:127.0.0.1:18080 <aliyun-host>
  # 外部客户端下载测试文件
  curl -o /dev/null -w 'size=%{size_download} time=%{time_total} speed=%{speed_download}\n' http://<阿里云IP>:18080/<测试文件>
  ```
- 或使用 frp：NAS 跑 frpc 把 18080 映射到阿里云 frps 的 18080，再从外部客户端测速。
- 记录：路径可用性、实测吞吐（应接近阿里云出方向带宽）、丢包/延迟；测试结束停止临时隧道并关闭端口。
- 这一步验证架构流量路径，不代表平台实现；不替代 Phase 1 的隧道/网关验收。

## 七、判定门槛与 Go / No-Go

| 项目 | 通过标准 | 不通过时的处理 |
| --- | --- | --- |
| 阿里云出方向带宽 | 记录实测值；建议 ≥ 10 Mbps 可常规支持 HTTP 分享与 BT TCP 中转（仍限速 ≤ 60–70% 带宽）；3–10 Mbps 仅少量分享 + 低限速 BT 中转；< 3 Mbps 不建议大文件分享/中转 | 调整 `ADEP_BT_RELAY_MAX_KBPS` / `MONTHLY_BUDGET_GB`；关闭或极低限速中转；依赖 IPv6 直连/出站；考虑升配或 Phase 2 独立大带宽 relay |
| 家宽上行 | 记录实测值；建议 ≥ 10 Mbps 以获得可用做种/分享 | 记录预期，必要时在 Service 设上传/分享限速 |
| IPv6 直连 | 外部 IPv6 可访问 NAS 18080；Docker 能 `[::]` 发布；测试期前缀稳定；路由器可放行端口 | 关闭 `ipv6_direct` 默认；仅用 BT TCP 中转与出站做种；作为 Phase 1 非阻塞项记录 |
| NAS Docker/buildx | 本机架构（本次 amd64）`docker buildx build --load` 成功；构建耗时合理；磁盘剩余建议 ≥ 500 GB（本次实际 395 GB，低于建议但够 Phase 1 测试，已记录风险） | 先修环境/换镜像源；若失败，Phase 1 需临时启用「预构建镜像 load」兜底并请用户确认（与「首版 Agent 构建」决策冲突，需显式记录）；磁盘不足扩容或规划冷归档 |
| Hub 资源 | 阿里云有足够内存/磁盘运行 Hub（本次要求改为复用现有 adep-app + 1Panel OpenResty，不新增 Caddy）+ 轻量 relay；80/443/16881 可放行；域名 HTTPS 可用；available 内存建议 ≥1 GB、根盘 ≥10 GB 可用 | 本次实测 available ~596 MiB、根盘可用 ~9.2 GB、16881 未放行、通配证书过期 → 按「调整后 Go」：复用现有进程与 OpenResty、控制 RSS 增量、清理无用镜像/空闲 pool 容器或升配；安全组/证书作为 Phase 1 前置项 |
| 上游访问 | NAS 能访问至少一个可用上游源或镜像；能拉取构建基础镜像 | 本次实测 GitHub raw 与常见镜像不可用/极慢 → Phase 1 必须配置 `local_file` 或自建/代理镜像；调整默认上游 |
| 临时隧道 | 可选：路径可达、吞吐接近预期 | 作为参考，不直接阻塞；Phase 1 隧道实现后必须补验收 |

**结论填写**：☐ Go（按推荐参数进入 Phase 1） ☑ 调整后 Go（列出调整项） ☐ No-Go（列出阻塞项与需用户决策事项）

> 实测日期：2026-12-18（UTC+8）。临时测试规则、容器与监听均已清理；未修改路由器 UCI 配置、阿里云安全组、证书或现有生产服务。测试未写入任何密码、私钥、token；路由器 PPPoE 凭据等敏感输出未落盘。
>
> 测试环境备注：阿里云默认 SSH 公钥认证单次握手约 10 秒（服务端响应慢），带宽测试使用 SSH ControlMaster 复用连接后再计时；非 iperf3。阿里云无公网 IPv6；Mac 无公网 IPv6；外部 IPv6 入站使用 TCPLab 的远程 TCP 端口探测 API（从阿里云调用，探测节点在外部 IPv6 网络）。

## 八、实测记录（已回填）

| 项目 | 实测值 / 结果 | 备注 |
| --- | --- | --- |
| 测试日期与网络环境 | 2026-12-18；Mac 出口 `198.51.100.20`（无公网 IPv6）；阿里云 `203.0.113.10`；家宽出口 IPv4 `198.51.100.30`，LAN IPv6 前缀 `2001:db8:6ce9:8200::/60` | 阿里云、路由器、NAS 均通过 SSH 操作 |
| 阿里云实例规格（CPU/内存/磁盘/地域） | 2 vCPU（Intel Xeon）/ 1870 MiB RAM / 根盘 40 GB；系统 Alibaba Cloud Linux 3（Anolis，内核 5.10，x86_64）；主机名 `iZexample0000000000000Z` | 地域需控制台确认；实例无公网 IPv6（只有 Tailscale ULA） |
| 阿里云公网带宽规格与计费方式 | Phase 0 时未能从元数据/CLI 读取；**2026-12-18 控制台确认：公网带宽 3 Mbps，计费方式「按固定带宽」**（订单 2001803353700299 配置为「带宽 3072 Kbps，按固定带宽」；实例详情「公网带宽 3 Mbps / 带宽计费方式 按固定带宽」） | 不限流量、无按 GB 计费；实测 ~3.6 Mbps 与实际带宽接近，属短时波动；详见 §十.6 |
| 阿里云出方向吞吐（Mbps） | **约 3.6 Mbps（~0.45 MB/s）**：Mac 与 NAS 经 HTTPS 下载同一静态文件（721,067 B 用 1.60–1.75 s，约 0.41–0.45 MB/s）；SSH 复用连接测得 3.57 Mbps | 两个不同网络结果一致；显著低于 10 Mbps 门槛，属于「3–10 Mbps：仅少量分享 + 低限速中转」档 |
| 阿里云入方向吞吐（Mbps） | SSH 复用连接 Mac→Aliyun 约 **10.8 Mbps**；Aliyun 从阿里云镜像站下载约 **91 Mbps**（11.4 MB/s） | 入方向明显高于出方向；公网入方向真实峰值仍受测试路径影响 |
| 阿里云磁盘剩余（GB） | 根盘 40 GB 已用 29 GB，**可用 9.2 GB（76% used）**；Docker 镜像 60 个共 9.58 GB，其中 **可回收 7.5 GB（78%）** | 上线前可清理无用镜像/构建缓存（需运维窗口确认）；Hub 元数据与日志必须小且轮转 |
| 阿里云可用内存（MB） | 总 1870 MiB，已用 1274.8 MiB，free 439.1 MiB，**available 596.2 MiB**；Swap 10 GiB 已用约 1 GiB；现有 `adep-app` RSS 约 **346.5 MiB**、CPU 1.34%，healthy | available < 1 GB，内存紧张是 Hub 首要资源约束；建议复用现有 `adep-app` 进程扩展，不新增 Caddy/独立 DB/额外容器 |
| 家宽下行 / 上行（Mbps） | NAS 下行：Cloudflare `2.9 MB/s`（~23 Mbps）、阿里云镜像 `12.56 MB/s`（~100 Mbps）；NAS 上行（到 Cloudflare，10 MB POST）：`3.59 MB/s`（**~28.7 Mbps**） | 家宽上行满足 ≥ 10 Mbps；实际运营商套餐/峰值未确认；家庭数据面应作为主路径 |
| NAS 型号 / 架构 / 内存 | 主机 `NAS-01`，Debian 12 bookworm，内核 `6.18.x`，**x86_64 / amd64**，32 核，124 GiB RAM（可用约 59 GiB），Swap 15 GiB | 用户 `wyq` 有 `docker` 组与免密 sudo；默认路由经 `eth0`（192.168.1.234）；Tailscale `100.64.0.10` |
| NAS 数据盘剩余（GB）/ 文件系统 | `/vol1`：btrfs 1.9 TB，已用 1.5 TB，**可用 395 GB（80% used）**；`/vol1/docker` 为 Docker data-root；`/vol02` 为 CIFS（SMB 3.1.1）11 TB 可用 5.0 TB；`/tmp` 可写 | 默认数据根改用 **`/vol1/adep`**，不使用 `/volume1/adep`；可用空间低于 500 GB 建议值但满足 Phase 1 测试；CIFS 网络盘不作为 Docker/BT 默认数据根 |
| NAS Docker / compose / buildx 版本 | Docker 28.5.2（client/server），buildx v0.29.1（BuildKit v0.25.2，`linux/amd64`），compose 可用；registry mirrors：`docker.fnnas.com`、`registry.hub.docker.com` | 已有基础镜像：`alpine:latest`、`nginx:alpine`、`debian:12`、`python:3.11-slim-bookworm`、`python:3.12-slim`、`oven/bun:1.3.14-alpine` 等 |
| Cgroup / 存储驱动 | cgroup v2 / overlay2；`/etc/docker/daemon.json` 配置 data-root `/vol1/docker`、live-restore、json-file 日志轮转 | 满足约束 |
| buildx 本机构建冒烟（成功/耗时） | **成功，0.85 s**（`debian:12` 临时 Dockerfile，`docker buildx build --load -t adep-buildtest:local .`，`docker run` 输出 `ok`；临时目录与镜像已删） | 说明 NAS 本地构建可行且快；基础镜像拉取走现有本地镜像/镜像站 |
| 基础镜像拉取是否可用/加速 | Docker Hub 镜像站已配置；本地已有 Python 3.11/3.12、Debian 12、nginx、alpine、Bun 镜像 | 新基础镜像拉取速度未单独压测，Phase 1 构建前先验证 |
| 全局 IPv6 地址与前缀长度 | 路由器 `br-lan`：`2001:db8:6ce9:8200::1/60`（`pppoe-wan` 另有 `2001:db8:6001:55ed:.../64`）；NAS `eth0`：`2001:db8:6ce9:8200:f6c7:82be:dcbe:3dc2/64`；NAS `wlan0`：`::bf0/128`、`2001:db8:f00d:b5b0/64`；`curl -6 ifconfig.co` 返回 `eth0` 地址 | NAS IPv6 出站正常；默认路由经 `eth0` |
| 前缀 30–60 分钟是否变化 | 未做数小时等待观测；但已证实**动态性**：路由器 `forward_wan` 原有 `kf_all` 规则指向旧地址/旧前缀 `2001:db8:6c08:9d00::ebf`，而当前前缀为 `2001:db8:6ce9:8200::/60`；`eth0` 地址观测时 `valid_lft≈2962 s`、`preferred_lft≈262 s`（DHCPv6 会续租） | **必须按动态地址设计**：路由器按 NAS MAC / 动态 nft set 放行，Agent 周期上报最新 IPv6；不能写死单条 IPv6 地址防火墙规则 |
| 外部 IPv6 访问 NAS 18080 | **通过（加路由器临时规则后）**：加规则前 TCPLab 返回 `status=closed`（elapsed 266 ms）；加临时 nft `forward_wan` 规则后 18080 返回 `status=open`（elapsed 1286 ms） | 外部验证经 TCPLab 的 IPv6 探测（从阿里云调用 API）；测后已删除规则并停止监听 |
| Docker `[::]` 发布 18080 | **IPv6 侧通过，但为 IPv6-only**：`docker run -p '[::]:18081:80' nginx:alpine` 本地 IPv6 访问 200、外部 TCPLab 18081 `status=open`（304 ms）；本地 IPv4 `192.168.1.234:18081` 拒绝连接；`ss` 仅显示 `*:18081` | 需要局域网 IPv4 时须同时发布 `0.0.0.0` 与 `[::]`（双绑定）；公网直连走 IPv6 |
| 6881 TCP/UDP 测试（有客户端时） | 未做（无现成 BT 客户端）；Phase 1 用 Service 6881 实测 TCP/UDP 入站与出站做种 | 需路由器动态放行 6881；UDP 仅直连，不做中转 |
| 临时隧道吞吐（可选） | 未做独立 frp/SSH 隧道吞吐压测；但已实测阿里云出方向 ~3.6 Mbps 与家宽上行 ~28.7 Mbps，可直接推算「NAS → 阿里云 → 客户端」上限约 3.6 Mbps，不作为大文件路径 | Phase 1 不依赖临时隧道 |
| GitHub raw / 上游可用性 | **不可用/极慢**：NAS 上 `raw.githubusercontent.com` 10 s 仅 212,793 B（~21 KB/s）后超时；jsDelivr 返回 403；`raw.gitmirror.com`、`ghfast.top` 连接失败；`ghproxy.net` 10 s 仅 32 KB（~3.3 KB/s） | Phase 1 必须支持 `local_file` 上游或自建/代理镜像；首个 `zh_hans` 目录先用本地上传/自建镜像导入 |
| 域名解析 / HTTPS 可用性 | `adepdoc.jajabjbj.top`、`adep.jajabjbj.top`、`adep.top` 均解析 `203.0.113.10`；`adep.jajabjbj.top`/`adep.top` 证书 CN=`adep.top`，`notAfter=2026-12-25`；`adepdoc.jajabjbj.top` 使用 `*.jajabjbj.top` 证书，**已于 2026-12-17 10:46 UTC 过期**并 301 跳转到 `doc.adep.top` | 新增 `box` 子域前必须修复 1Panel/OpenResty 自动续期；不要依赖过期通配符证书 |
| 80/443/16881 端口放行检查 | 从 Mac 访问 `203.0.113.10`：80、443 可连，**16881、18080 超时（安全组未放行）**；服务器内无 `aliyun` CLI 凭据且元数据超时，无法从 SSH 修改安全组 | 16881/tcp 需在阿里云控制台安全组手动放行后才能验收 BT TCP 中转；80/443 由 1Panel OpenResty 占用 |
| 结论（Go/调整/No-Go）与参数建议 | **调整后 Go**：允许进入 Phase 1，但按下方约束修改设计/参数后实施 | 建议：`ipv6_direct=true`（有条件）；Hub 大文件代理默认关闭；`ADEP_BT_RELAY_MAX_KBPS=1024`；`ADEP_BT_RELAY_MONTHLY_BUDGET_GB=100`；数据根 `/vol1/adep`；复用现有 adep-app + OpenResty |

### 关键补充事实与风险

1. **Hub 内存是首要瓶颈**：available 仅约 596 MiB，现有生产 `adep-app` 已占约 347 MiB；阿里云 80/443 已由 1Panel OpenResty 占用，不能再起一个新 Caddy。Phase 1 Hub 必须复用 `/opt/adep` 现有部署与 OpenResty vhost，不新增独立数据库/边缘容器，扩展后的 RSS 增量需控制在约 100 MiB 内；若不足，先清理无用 Docker 镜像（可回收 ~7.5 GB）/停掉空闲 `adep-pool` 容器，或升级阿里云内存。
2. **阿里云出方向 ~3.6 Mbps 决定数据面不能走云**：3.6 Mbps ≈ 0.45 MB/s，10 GB 文件经阿里云需约 6.2 小时，HTTP 分享与 BT 中转都不可作为主路径。主路径改为「NAS IPv6 直连 + 出站做种」；阿里云只负责控制面、管理 API、目录元数据与小文件；HTTP 分享默认返回 IPv6 直连 URL，Hub 文件代理默认关闭（`share.hub_proxy_enabled=false`），仅在明确开关下对极小文件/测试启用并限速。目录整包约 21.8 MB，首次经 Hub 拉取约 48 秒、命中 304 后流量很小，可保留 Hub 域名作客户端兼容地址，也支持 IPv6 直连备用地址。
3. **IPv6 可用但地址是动态的**：外部 TCP 入站已验证通过，但路由器原静态 IPv6 规则已过期失效，NAS 地址/前缀会变化。Phase 1 必须实现：（a）路由器侧动态放行（按 NAS MAC/DUID 维护 nft set，只放行固定 BT 6881 TCP/UDP 与 Service HTTP 公开端口，默认拒绝其他入站）；（b）Agent 周期采集并上报当前全局 IPv6（仅使用默认路由所在接口地址）；（c）Hub 展示与分享链接自动跟随最新地址（或提示地址更新）。若动态更新未就绪，将 `ipv6_direct` 置为 `false`，退回「出站做种 + 低限速 TCP 中转」，不阻塞 Phase 1 其他功能。
4. **Docker 发布细节**：`-p '[::]:port:containerPort'` 在这台 Docker 上是 IPv6-only；若需 LAN IPv4 访问，同时发布 `0.0.0.0` 与 `[::]` 两个 host binding（Phase 1 实测确认无端口冲突），或让 Service 自己监听双栈。公网 HTTP 分享保持只走 IPv6，避免管理 API 暴露。
5. **上游目录源**：当前在 NAS 上所有测试过的 GitHub raw 及免费镜像均不可用或极慢；Phase 1 必须把 `local_file` 上游作为一等路径，并支持自建/代理镜像（例如把 `ZH_Hans_catalog.json` 上传到 NAS 本地或自建 Gitea/对象存储提供 URL）。默认官方地址保留为可选但不应作为唯一来源；验收时明确使用可用上游。
6. **存储**：`/vol1` 可用 395 GB，低于 Phase 0 建议的 500 GB；Phase 1 可运行（几部游戏/测试足够），但长期做种需扩容或规划把冷数据归档到 `/vol02` CIFS（网络 SMB 不适合 libtorrent 活跃任务与 Docker data-root，不建议作为默认数据卷）。`bt.min_free_space_gb=50` 继续保留。
7. **安全组与证书**：16881/tcp 尚未放行（需控制台手工加规则并限制来源/评估风控）；`*.jajabjbj.top` 通配证书已过期、`adep.top` 证书 2026-12-25 到期，Phase 1 部署 `box` 子域前必须先修复自动续期。
8. **临时测试清理**：路由器临时 nft 规则（handle 3465）已删除，`forward_wan` 无 `phase0` 残留；NAS Python 监听（PID 2817683/2817682）已停止，容器 `adep-v6test` 已删除，`/tmp` 测试文件已清理；阿里云 `/tmp` 测试文件已清理。

### 进入 Phase 1 前必须完成/确认的动作（阻塞项与前提）

| 项 | 动作 | 状态 |
| --- | --- | --- |
| 阿里云安全组 | 在控制台放行 `16881/tcp`（BT TCP 中转）；确认 22 限制来源；记录带宽峰值/计费方式与月流量单价 | **全部完成**：16881 已放行并实测（测后清理）；带宽/计费已确认（3 Mbps 按固定带宽、不限流量，见 §十.6）；22 仍建议按来源限制。**2026-12-19 更新：BT 中转降级为默认关闭的实验项，16881 从默认 compose/1a/1c 移除（见 `10-review-and-decisions.md` §九）** |
| 阿里云内存 | 复用 `/opt/adep` 现有 `adep-app` 与 1Panel OpenResty；评估扩展后 RSS；必要时清理无用 Docker 镜像（约 7.5 GB 可回收）或停空闲 `adep-pool` 容器；不足则升配 | **已完成检查**（见 §十.5）：available 656 MiB、`adep-app` RSS 302 MiB、旧镜像 7.5 GB 可回收；结论：按 RSS 增量 ≤100 MiB 可在现机扩展 |
| 证书 | 修复 1Panel/OpenResty 自动续期（`*.jajabjbj.top` 已过期，`adep.top` 2026-12-25 到期），再新增 `box` 子域 | **已完成**：`*.jajabjbj.top` 18:02、`adep.top`/`*.adep.top` 18:34（补 Cloudflare 授权后），均至 **2027-03-18** 并外部验证（见 §十.4） |
| 路由器 IPv6 动态放行 | 用路由器脚本/热插拔按 NAS MAC/DUID 更新 nft set（只放行 6881 TCP/UDP 与 HTTP 直连端口）；重启与地址变化后自动恢复 | **已完成基础落地**（2026-12-18：`tsb_nas6` set + 三条规则 + 每分钟同步脚本 + S99 init；外部 TCPLab 18080/6881 open、18081 closed；整机重启/前缀切换长期验证待做） |
| Agent IPv6 上报 | 周期采集默认路由接口的全局 IPv6 并上报 Hub；地址变化更新分享/目录展示 | **已实现**（1a 单元 P：Agent 心跳周期采集默认路由接口全局 IPv6 并上报，Hub 节点 `ipv6` 随心跳更新、变化记 `ipv6_changed` 事件；`direct_url` 由 Hub 按最新 IPv6 动态生成） |
| 上游目录 | 准备可用 `local_file` 或自建镜像源作为 `zh_hans` 主源；验证至少一个源可同步 | **已完成**（2026-12-18：Gitea 镜像 `a/switch-game-collection` 已发布，`zh_hans` 整包/增量 git blob 与上游一致，NAS 整包 0.23 s） |
| 数据盘 | 使用 `/vol1/adep`；监控剩余空间（395 GB 起），长期扩容另议 | 已确认路径 |

> 结论：**调整后 Go**。Phase 1 按以上约束执行：复用现有阿里云 adep/OpenResty；IPv6 直连为默认主路径但依赖动态地址/防火墙与 Agent 上报；不在阿里云代理大文件；BT TCP 中转已降级为默认关闭的实验项（启用时沿用 `max_kbps=1024`、`monthly_budget_gb=100`）；上游先走本地/自建源。若地址动态更新或证书修复无法完成，则先关闭 `ipv6_direct`（退回仅出站做种），但可继续 Phase 1 控制面/Service 本地联调。

## 九、Phase 0 交付物与后续（已回填）

1. 实测结果已回填到本文件 §八（2026-12-18），结论为「调整后 Go」。
2. 已据实测同步更新 `01`–`07`、`09`、`10` 与 `README.md`：`/vol1/adep` 数据根、amd64 构建、复用现有 `/opt/adep` + 1Panel OpenResty（不新增 Caddy）、`ipv6_direct=true`（有条件）、Hub 大文件代理默认关闭、BT TCP 中转 `1024 kbps / 100 GB`、本地/自建上游为主、证书与安全组前置项。
3. 下一步：完成 §八 动作表的前置项（控制台放行 16881、修复证书续期、路由器动态 IPv6 放行脚本 + Agent 上报、准备可用上游源、Hub 内存/磁盘检查）后，按 `07-roadmap.md` Phase 1（1a 平台最小闭环、1b Service MVP、1c 十条验收）开始编码；**当前仍不落地业务代码**。
   > 2026-12-19 注：本节为 2026-12-18 的时点记录。此后 1a 平台已实现 A–R 单元（见 `12-implementation-progress.md`），1b Service 仍未落地代码；16881 中转与"当前仍不落地业务代码"的表述均以 `07-roadmap.md` v3 与 `10-review-and-decisions.md` §九 为准。
4. 临时测试资源（路由器 nft 规则、NAS 监听/容器、阿里云 `/tmp` 文件）已清理；若后续某项（如动态 IPv6 或证书）无法完成，按对应降级开关记录并请用户决策，不带假设进入开发。

## 十、Phase 1 前置项落地记录（2026-12-18）

> 本记录为 Phase 0 之后、Phase 1 编码之前的前置项处理结果；仅基础设施/运维配置与上游镜像准备，**未落地业务代码**（时点为 2026-12-18；1a 平台实现见 `12-implementation-progress.md`）。未记录任何密码、私钥、token 或 PPPoE 凭据。

### 1. 阿里云安全组与 `16881/tcp`

- 2026-12-18 在阿里云启动临时 Python TCP 监听 `0.0.0.0:16881`，从 Mac 执行 `nc -vz -w 5 203.0.113.10 16881` 成功（来源 `198.51.100.20`），确认控制台安全组已放行且主机防火墙允许。
- 临时进程与 `/tmp/tsb-16881.*` 已删除；当前 `16881` 无监听（`18080` 无监听属预期，大文件不由 Hub 代理）。~~正式 BT TCP 中转服务仍属 Phase 1 实现与验收。~~ **2026-12-19 审查后：BT TCP 中转降级为实验项、默认关闭，不属 Phase 1 实现与验收；16881 从默认 compose/1a/1c 移除（见 `10-review-and-decisions.md` §九）。**

### 2. 自建上游目录镜像（Gitea）

- Gitea 地址 `https://git.a.jajabjbj.top:6602`（版本 28.3.2，用户 `a`）；新建 public 仓库 `a/switch-game-collection`（默认分支 `main`，commit `e39dd6f`），内容来自 GitHub `Langegen/switch-game-collection` 的 `main`：
  - `zh_hans/ZH_Hans_catalog.json`：21,832,563 B，JSON 数组 7,387 条，git blob SHA1 `52485f4cf986925f81258ee86e58a2916d5a3575`（与上游 tree 一致）。
  - `zh_hans/catalog_diff.json`：163,856 B，JSON 对象（`version, generated_at, window_hours, deleted_topic_ids, added_or_updated`），git blob SHA1 `d94083b20a999f0404e0fbd21243b91e65fe81cd`。
  - `README.md`：注明镜像范围（当前仅 `zh_hans`，未镜像源仓库 `covers/`、`homebrew/` 等）。
- 下载说明：Mac 直连 GitHub 单连接约 40–150 KB/s，并行分片被限流/超时失败；最终经 `https://gh-proxy.com/https://raw.githubusercontent.com/...` 6 分片并发下载成功并用 git blob SHA1 校验一致。该过程仅用于一次导入，不代表 NAS 运行时上游可用。
- 可用地址（Mac 与 NAS 均实测 HTTP 200、content-length 正确）：
  - `https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json`
  - `https://git.a.jajabjbj.top:6602/a/switch-game-collection/raw/branch/main/zh_hans/catalog_diff.json`
- 性能：NAS 拉取整包 21,832,563 B 用时 0.23 s（约 95 MB/s，可能命中本机/局域网缓存），256 KB Range 约 4.4 MB/s，diff 约 3.7 MB/s；Mac 约 0.81 MB/s。作为 `zh_hans` 上游可用；Phase 1 仍保留 `local_file`、多上游与镜像列表能力，建议后续在 TorrentSeedBox 内支持定时从该 Gitea 拉取/校验。
- 未镜像源仓库其余目录（covers/homebrew 等）；多语言按需再补。

### 3. 路由器动态 IPv6 放行

- 设备：OpenWrt 24.10.5（`ssh -p 2233 root@192.168.1.1`），LAN `br-lan`；NAS 两个 MAC：`02:00:5e:10:00:01`（`eth0`，默认路由，192.168.1.234）与 `02:00:5e:10:00:02`（`wlan0`，192.168.1.249），hostname `NAS-01`；LAN IPv6 前缀 `2001:db8:6ce9:8200::/60`。
- 防火墙配置备份：`/root/firewall.bak-20261218-1720`。新增 UCI：
  - `firewall.@ipset[0]`：`name='tsb_nas6'`、`family='ipv6'`、`match='dest_ip'`、`reload_set='1'`。
  - `firewall.@rule[11]` `TSB-NAS-HTTP-18080`、`@rule[12]` `TSB-NAS-BT-TCP-6881`、`@rule[13]` `TSB-NAS-BT-UDP-6881`：`family=ipv6 src=wan dest=lan ipset=tsb_nas6 target=ACCEPT`，协议/端口分别为 `tcp/18080`、`tcp/6881`、`udp/6881`。规则生成在 `forward_wan` 的 `reject_to_wan` 之前；`dest='lan'` 必不可少（缺失时会错误落入 `input_wan` 导致全部 closed）。
- 同步脚本 `/usr/sbin/tsb-nas6-sync`（POSIX sh，幂等）：确认 `inet fw4 tsb_nas6` 存在后，汇总 `ip -6 neigh show dev br-lan` 中匹配两个 NAS MAC 的全局 IPv6、`/tmp/hosts/odhcpd` 中 `NAS-01` 的 DHCPv6 地址、可选 `/etc/tsb-nas6-hints`（每行一个 IPv6，未创建），排序去重；与 set 当前元素比较，有变化才 `flush set` + `add element`，经 `logger -t tsb-nas6` 记录。
- 持久化：`/etc/init.d/tsb-nas6`（START=99/STOP=10，boot/start/reload 调用同步脚本，已 enable，`/etc/rc.d/S99tsb-nas6` 存在）；`/etc/crontabs/root` 增加 `*/1 * * * * /usr/sbin/tsb-nas6-sync >/dev/null 2>&1`；`crond` 原本运行；无变化时不重复写日志。
- 实测：NAS 临时监听双栈 `18080/18081/6881`，从阿里云调用 `POST https://tcp.lc/api/v2/port/check`（`Content-Type: application/json`，带 Origin/Referer；测完已停止监听并清理临时文件）：`18080 open`、`6881 open`、未放行对照 `18081 closed`；路由器 `forward_wan` 规则计数器命中。`fw4 check` 通过，`firewall reload` 保留 set；`firewall restart` 后 set 变空，由脚本重建并重新填充。当时 set 含 3 个全局地址（`2001:db8:6ce9:8200::bf0`、`...:2001:db8:f00d:b5b0`、`...:f6c7:82be:dcbe:3dc2`，来自 NAS 两个接口）。
- 边界与待验证：未整机重启路由器/真实前缀切换（不主动断家庭网络），长期恢复依赖 S99 init + cron；UDP 6881 未做外部 UDP 探测；当前 set 可能同时包含 `wlan0` 地址，后续 Agent 上报/分享只使用默认路由接口地址，可考虑同步脚本只保留默认路由接口；`/etc/tsb-nas6-hints` 尚未创建；旧静态规则 `kf_all` 仍指向过期地址（未删除，当前无流量），Phase 1 可清理。

### 4. 1Panel 证书续期修复

- 环境：阿里云 1Panel 以系统服务运行（`1panel-core`/`1panel-agent`，监听 `0.0.0.0:34057`），OpenResty 容器 `openresty` 使用 1Panel 站点证书；证书记录位于 `/opt/1panel/db/agent.db` 的 `website_ssls` 表；1Panel 自动证书任务每 6 小时运行（00/06/12/18 点）。
- 根因：
  1. `website_ssls` id=4（`*.jajabjbj.top` 通配）：原 `primary_domain=adep.jajabjbj.top`、`domains=*.jajabjbj.top,jajabjbj.top,*.adep.jajabjbj.top`，1Panel 将 `primary_domain` 前置拼入 SAN，导致 `adep.jajabjbj.top` 与 `*.jajabjbj.top` 同请求，Let's Encrypt 返回 `400 malformed: Domain name "adep.jajabjbj.top" is redundant with a wildcard domain in the same request`；该证书已于 2026-12-17 10:46:36 UTC 过期。日志：`/opt/1panel/log/ssl/adep.jajabjbj.top-ssl-4.log`。
  2. `website_ssls` id=3（`adep.top`，`domains=*.adep.top`，`dns_account_id=<id>` AliYun）：续期 DNS-01 传播校验使用系统递归 DNS `100.100.2.136`/`100.100.2.138` 超时，清理阶段 AliYun API `context deadline exceeded`；证书有效期至 2026-12-25 08:19:15 UTC。日志：`/opt/1panel/log/ssl/adep.top-ssl-3.log`。
- 修复（2026-12-18 约 17:12）：先备份数据库到 `/root/1panel-agent.db.bak-<时间戳>`（Python sqlite3 版本较旧无 `backup`/`VACUUM INTO`，使用 `iterdump` 导出备份），再更新 `website_ssls`：
  - id=4：`primary_domain='jajabjbj.top'`，`domains='*.jajabjbj.top,*.adep.jajabjbj.top'`，`nameserver1='223.5.5.5'`，`nameserver2='119.29.29.29'`，更新 `updated_at`；SAN 变为 `jajabjbj.top, *.jajabjbj.top, *.adep.jajabjbj.top`，覆盖 `adep.jajabjbj.top` 及二级子域且无冗余。
  - id=3：`nameserver1='223.5.5.5'`，`nameserver2='119.29.29.29'`。
  - 执行 `pragma wal_checkpoint(FULL)` 后 `1pctl restart core`，`1pctl status core` 运行正常；未改动 1Panel 管理密码、DNS 凭据或站点配置。
- 站点引用：website 3 `adep.jajabjbj.top`（Running，ssl 4）、website 5 `adepdoc.jajabjbj.top`（Stopped，ssl 4）、website 2 `test.adep.top`（Running，ssl 3）、website 12 `adep.top`（Running，ssl 3）。
- 18:00 自动续期结果（2026-12-18 18:02–18:09）：
  - **`*.jajabjbj.top` 续期成功**：日志 `/opt/1panel/log/ssl/jajabjbj.top-ssl-4.log` 显示 `Validations succeeded`、`Server responded with a certificate`、`更新网站证书成功`；`website_ssls` id=4 `status=ready`、`expire_date=2027-03-18 09:03:55 UTC`（`notBefore=2026-12-18 09:03:56 UTC`，SAN `jajabjbj.top,*.jajabjbj.top,*.adep.jajabjbj.top`）。`/opt/1panel/www/sites/adep.jajabjbj.top/ssl/fullchain.pem` 与 `adepdoc...` 均更新；从 Mac 外部 `openssl s_client` 验证 `adepdoc.jajabjbj.top:443` 返回新证书（serial `0665FC1B...`，至 2027-03-18）。
  - **`adep.top` 仍在 DNS-01 传播阶段卡住**：18:00 任务把 TXT 写入 AliYun 账号，但 `adep.top` 的权威 NS 是 Cloudflare（`aldo.ns.cloudflare.com`/`ivy.ns.cloudflare.com`，与 `jajabjbj.top` 的 `dawn/anton` 不同账号），公网查不到 TXT。进一步测试 1Panel `website_dns_accounts` id=<id>（`cf`）的凭据对 Cloudflare API 仅返回 `jajabjbj.top` zone（`adep.top` zone_count=0），无法管理 `adep.top`。尝试切到 `cf` 账号后验证不可用，已恢复 id=3 `dns_account_id=<id>`、`status=ready` 并写入阻塞说明；`/root/1panel-agent.db.bak-<时间戳>` 为再次备份。`adep.top` 当前证书至 2026-12-25 08:19:15 UTC；**需在 Cloudflare 为对应 token 增加 `adep.top` 的 Zone/DNS 编辑权限（或提供管理 `adep.top` 的 token / 改回 AliYun DNS）后在 12-25 前验收续期**（用户随后已补充 token，结果见下方“补充（19:34 复核）”）。
  - 观察：`/opt/1panel/www/conf.d/` 中 `adep.jajabjbj.top.conf` 活动文件不存在（仅历史 `.bak-*`），website 3 在 1Panel 中仍显示 Running；因此外部 SNI `adep.jajabjbj.top` 落到默认 `adep.top` 站点并返回 `adep.top` 证书（serial `063FEC63...`）。`adepdoc.jajabjbj.top` 活动 conf 存在且已使用新通配证书。  - **补充（19:34 复核）**：`adep.top`/`*.adep.top` 重新签发成功——`website_ssls` id=3 绑定的 Cloudflare 账号改为用户新加的 `website_dns_accounts` id=3，`notBefore=2026-12-18 10:34:16 UTC`、`notAfter=2027-03-18 10:34:15 UTC`；外部 `openssl s_client` 对 `adep.top`、`test.adep.top` 均返回新序列号 `05CF975B4C86406887485E2EBE455726DBB2`，`https://adep.top/` 返回 200。`adep.jajabjbj.top` 仍因活动 conf 缺失回落到默认站点并返回 `adep.top` 证书（该旧域已下线，如保留需单独加 301）。

### 5. Hub 资源检查与域名结论（2026-12-18 19:30）

- **内存**：total 1870 MiB、used 1214 MiB、available **656 MiB**；swap 10 GiB 已用约 1 GiB。`adep-app` RSS **302 MiB**；其余（headscale 37 MiB、tailscale 20 MiB、openresty 17 MiB、postgres 11 MiB 等）合计较小。运行容器 17 个，其中 8 个空闲 `adep-pool`（`adep-runtime`）各 11–16 MiB、合计约 100 MiB。
- **磁盘**：根盘 40 GB，已用 29 GB，可用 **9.2 GB（76%）**；`docker system df` 显示镜像 9.578 GB、可回收 **7.502 GB（78%）**，主要是一批 767 MB 的 `adep` 构建 tag（`20261214*`–`20261217*`、`adep:incr-*`）以及 3 个 dangling 镜像（约 321 MB）。
- **结论**：现机可承载 Phase 1 Hub（复用 `adep-app` 进程扩展），前提是 RSS 增量 ≤100 MiB、不新增容器/DB；磁盘虽可用 9.2 GB，但建议在上线前把 `adep` 回滚 tag 收敛到近 2–3 个（预计释放 4–6 GB），并把日志/导出/缓存全部留在 NAS。本次**未删除任何镜像/容器**（回滚 tag 有保留价值，交由用户决定清理窗口）。
### 6. 阿里云带宽与计费确认（2026-12-18 19:40）

- **实例**：`i-example0000000000000`（`iZexample0000000000000Z`），规格 `ecs.e-c1m1.large`（2 vCPU / 2 GiB），地域 华南1（深圳），系统盘 40 GiB ESSD Entry，公网 IP `203.0.113.10`，主私网 `172.16.0.10`。
- **付费**：包年包月，**到期 <到期日>**，已开启「自动续费 1 年」（实付 ¥99）。
- **公网带宽**：**3 Mbps**，**带宽计费方式「按固定带宽」**（订单配置项写明「带宽：3072 Kbps，按固定带宽」）。含义：**按带宽包干、不限流量，不存在按 GB 的流量单价**，因此大文件经 Hub 代理不会产生流量超额账单；代价是出方向硬上限 3 Mbps（约 0.375 MB/s 理论、实测 0.41–0.45 MB/s）。
- **对方案的确认**：Phase 0 实测 ~3.6 Mbps 略高于 3 Mbps，属短时突发/测量窗口波动，不作为容量依据；`ADEP_BT_RELAY_MAX_KBPS=1024`（约占上限 1/3）与 `monthly_budget_gb=100` 仍保留——预算的目的从「省钱」转为「防止单个下载把 3 Mbps 打满、拖慢控制面与管理 API」。大文件分享继续默认走 NAS IPv6 直连，Hub 代理默认关闭。
- **同期控制台读数**：CPU 使用率 8.867%、内存使用率 65.747%、云盘使用率 75.37%（与 §十.5 的 available 656 MiB / 剩余 9.2 GB 一致）。
- **遗留**：安全组 22 端口仍建议收敛来源 IP（本次未改动）；如需临时提带宽，可在「更改带宽」按小时临时升级，用完回落到 3 Mbps。

- **域名结论**：Phase 1 服务域名定为 **`https://box.adep.top`**——`box.adep.top` 已解析到 `203.0.113.10`（Hub），由 `adep.top` 证书的 `*.adep.top` 覆盖（ssl id=3，至 2027-03-18），控制台继续用 `https://adep.top`（已代理到 `127.0.0.1:3000`）。`box.jajabjbj.top` 目前解析到家庭出口 IPv4 `198.51.100.30`（无公网 80/443，不可用），应删除或改指向 Hub；`adepdoc.jajabjbj.top` 仍 301 到 `doc.adep.top`。