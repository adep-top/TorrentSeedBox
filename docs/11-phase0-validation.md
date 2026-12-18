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
df -h /volume1   # 实际挂载路径按 NAS 调整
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
  docker run --rm --network adep-test-net -v /volume1/adep-test:/data alpine sh -c 'echo ok > /data/t && cat /data/t'
  docker network rm adep-test-net && rm -rf /volume1/adep-test
  ```
- 同时检查NAS 是否能拉取 Python/libtorrent 基础镜像或访问 Docker Hub/镜像加速；记录构建耗时（告警线：单次空镜像构建 > 2 分钟或 arm64 buildx 失败视为需要先修复）。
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
| NAS Docker/buildx | arm64/x86 本机架构 `docker buildx build --load` 成功；构建耗时合理；磁盘剩余 ≥ 500 GB | 先修环境/换镜像源；若仍失败，Phase 1 需临时启用「预构建镜像 load」兜底并请用户确认（与「首版 Agent 构建」决策冲突，需显式记录） |
| Hub 资源 | 阿里云有足够可用内存/磁盘运行 Hub + Caddy + 轻量 relay；80/443/16881 可放行；域名 HTTPS 可用 | 升配、精简 Hub 组件、延迟加载控制台或拆 relay；记录阻塞项 |
| 上游访问 | NAS 能访问至少一个可用上游源或镜像；能拉取构建基础镜像 | 配镜像源/代理/本地文件源；调整默认上游 |
| 临时隧道 | 可选：路径可达、吞吐接近预期 | 作为参考，不直接阻塞；Phase 1 隧道实现后必须补验收 |

**结论填写**：☐ Go（按推荐参数进入 Phase 1） ☐ 调整后 Go（列出调整项） ☐ No-Go（列出阻塞项与需用户决策事项）。

## 八、实测记录模板（测完回填）

| 项目 | 实测值 / 结果 | 备注 |
| --- | --- | --- |
| 测试日期与网络环境 | | |
| 阿里云实例规格（CPU/内存/磁盘/地域） | | |
| 阿里云公网带宽规格与计费方式 | | 控制台 |
| 阿里云出方向吞吐（Mbps） | | iperf3 -R / curl |
| 阿里云入方向吞吐（Mbps） | | iperf3 |
| 阿里云磁盘剩余（GB） | | |
| 阿里云可用内存（MB） | | |
| 家宽下行 / 上行（Mbps） | | |
| NAS 型号 / 架构 / 内存 | | |
| NAS 数据盘剩余（GB）/ 文件系统 | | |
| NAS Docker / compose / buildx 版本 | | |
| Cgroup / 存储驱动 | | |
| buildx 本机构建冒烟（成功/耗时） | | |
| 基础镜像拉取是否可用/加速 | | |
| 全局 IPv6 地址与前缀长度 | | |
| 前缀 30–60 分钟是否变化 | | |
| 外部 IPv6 访问 NAS 18080 | | |
| Docker `[::]` 发布 18080 | | |
| 6881 TCP/UDP 测试（有客户端时） | | |
| 临时隧道吞吐（可选） | | |
| GitHub raw / 上游可用性 | | |
| 域名解析 / HTTPS 可用性 | | |
| 80/443/16881 端口放行检查 | | |
| 结论（Go/调整/No-Go）与参数建议 | | 建议 `ADEP_BT_RELAY_MAX_KBPS`、`ADEP_BT_RELAY_MONTHLY_BUDGET_GB`、`ipv6_direct` 开关 |

## 九、Phase 0 交付物与后续

1. 将上表实测结果回填到本文件（或另建 `docs/phase0-results.md` 并在此引用）。
2. 根据结果更新 `06-deployment.md` 与 `09-adep-platform-extension-design.md` 中的中转限速/预算默认值、`ipv6_direct` 默认开关、是否需要升级阿里云或独立 relay。
3. 若结论为 Go / 调整后 Go，再按 `07-roadmap.md` Phase 1（1a 平台最小闭环、1b Service MVP、1c 十条验收）开始编码。
4. 若某项 No-Go，记录阻塞项与用户决策后再继续，不带假设进入开发。