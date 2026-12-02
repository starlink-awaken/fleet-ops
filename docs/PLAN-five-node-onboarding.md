# 单位 5 台新增/待纳管主机统筹落地方案（V6.2 定稿）

> **适用范围**：绿联 NAS（`unit-nas-01`）、X99 双路主机（`unit-hv-05`）、2 台 2011 Mac mini（`unit-bot-09` / `unit-bot-10`）与 1 台单位国产化办公电脑（本地独立节点，不入 Tailnet）。
> **架构真源**：[`ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md`](ARCHITECTURE-V6.2-UNIFIED-TAILSCALE.md) · **安全边界**：[`W4-04.md`](ARCHITECTURE-V6/v6.1-package/workpacks/W4-04.md)

---

## 一、两台 2011 Mac mini 的双系统取舍决策（已确认）

**结论：两台全部清空旧双系统，统一安装最小化 `Debian 13 (Trixie)` amd64 netinst（仅 SSH），与 `unit-bot-01..08` 构成 10 台同构 Bot 池。**

1. **淘汰老 macOS**：2011 款 `Macmini5,1`/`5,2` 原生最高止步 macOS 10.13（2017 年停更），无安全更新，Homebrew/Tailscale/TLS 全不兼容；单位侧已有 4 台 Apple Silicon Mac（`unit-mac-01..04`）+ 随身 MBP，无需保留。
2. **不保留裸机 Windows**：2 代酷睿双核跑 Win10/Win11 效率低且与 Linux `ansible/roles/base` 运维体系割裂。Windows 需求统一由 **X99 上的 Proxmox VE 9 Windows VM** 承接，支持按需启停、快照回滚与 VNC/RDP 操控。
3. **装机要点**：全盘清空旧系统，软件选择仅勾选 `SSH server` + `standard system utilities`（不装桌面环境），插网线后运行 [`onboard-unit-linux.sh`](../tools/onboard-unit-linux.sh) 自动配置静态 IP、监控与 Intel HM65 来电自启。

---

## 二、5 台设备 V6.2 四码合一命名、IP 与边界总览

Tailnet 纳管节点统一复用 `exec-host-01`（`192.168.77.10:17890`）控制面专用白名单代理；规划静态 IP 避开已有静态段（`.10/.11/.12`、`.21~.28`、`.30`、`.31`、`.33~.35`）与 DHCP 活跃段（`.200+`）：

| 物理设备 | 资产 ID | 标准访问名 | 确认系统 | 定位 / Tier / `node_types` | 网络与接入路径 |
|---|---|---|---|---|---|
| **单位 NAS**（绿联 DH4300 Plus） | `unit-nas-01` | **`unit-nas-01`** | 保留 UGOS Pro（Debian 12 aarch64） | `nas` · **T1** · `["storage"]` | `192.168.77.235` + Docker `ghcr.io/tailscale/tailscale:stable` (`TS_USERSPACE=false`) + `UG_SSH_INPUT` 放行 → **已上线 `100.78.228.91` (`reach = "tailnet"`)** |
| **X99 主机**（双路 2×18C/36T） | `x99-01` | **`unit-hv-05`** | **独立 Proxmox VE 9**（不入 Cluster） | `hypervisor` · **T1** · `["compute", "storage"]` | `192.168.77.36`；原生 `tailscaled` + [`enable-unit-tailscale-proxy.sh`](../tools/enable-unit-tailscale-proxy.sh) → `reach = "tailnet"` |
| **2011 Mac mini #A** | `bot-09` | **`unit-bot-09`** | **Debian 13 (Trixie)** | `worker` · **T2** · `["bot"]` | `192.168.77.29`；[`onboard-unit-linux.sh`](../tools/onboard-unit-linux.sh) `--macmini-power-on-ac` → `reach = "tailnet"` |
| **2011 Mac mini #B** | `bot-10` | **`unit-bot-10`** | **Debian 13 (Trixie)** | `worker` · **T2** · `["bot"]` | `192.168.77.41`；[`onboard-unit-linux.sh`](../tools/onboard-unit-linux.sh) `--macmini-power-on-ac` → `reach = "tailnet"` |
| **单位国产化电脑** | *(不入 `hosts.toml`)* | **单位本地非密办公 Agent 节点** | **保留原厂信创 OS**（麒麟 / 统信 UOS） | 本地离线/不涉密办公效率工位 | **单网卡留在单位办公网（不入 Tailnet / 不做双网桥接）**，仅由 MBP 通过自身办公网口（`en11`）本地访问 |

---

## 三、分节点落地执行设计

### 1. 单位 NAS（`unit-nas-01`）—— 已上线 Tailnet（`100.78.228.91`）
- **硬件/系统基线**：ARM64 8 核（序列号 `c838b3535d85cad3`） / 7.5 GiB 内存 / `/volume1` 11 TB（已用 40 GB，余量 99%），自带 Docker Compose v5.1.3、`/dev/net/tun`、NFS (`:2049`)、SMB (`:445`)、UPS NUT (`:3493`)。
- **关键坑点与解法**：
  - `/` 根分区为 16 GB UGOS `overlay` 固件层，故 Tailscale 采用 Docker 挂载 `/volume1/docker/tailscale/state` 持久化，并设置 `TS_USERSPACE: "false"` 启用宿主机内核 `tailscale0` 网卡；
  - 实测 `registry-1.docker.io` 从绿联直连超时，而 **`ghcr.io/tailscale/tailscale:stable`**（官方镜像源）从 `unit-nas-01` 直连实测畅通，无需改动绿联 `/etc/docker/daemon.json`；
  - 排查修复了 `/volume1/@docker/network/files/local-kv.db` 默认 `docker0` 网桥记录冲突导致的 `docker.service` 启动失败（原库已备份为 `local-kv.db.bak-20261202-091703`）；
  - 通过 [`deploy-unit-nas-tailscale.sh`](../tools/deploy-unit-nas-tailscale.sh) 生成的 `ensure-tailscale-ssh-fw.sh` 与 `unit-nas-tailscale-ssh-fw.timer` 在 UGOS `UG_SSH_INPUT` 链仅对 `tailscale0`（`100.64.0.0/10` 与 `fd7a:115c:a1e0::/48`）放行 TCP 22。
- **已落盘目录与验收结果**：
  - `/volume1/backups/{pve-vzdump,fleet-state,models-archive}` 已创建；
  - MBP 与 `control-01` 双端经 Tailnet `100.78.228.91` 直连 SSH 验收通过，已正式晋级 `reach = "tailnet"`。
  - **维护命令**（如需重建或巡检容器）：
    ```bash
    ssh -t unit-nas-01 'sudo bash /volume1/docker/tailscale/deploy-unit-nas-tailscale.sh'
    ```

### 2. X99 双路主机（`unit-hv-05`，`2×18C/36T` = `36C/72T`）—— 独立 PVE 9 最优方案
- **架构选择**：安装 **Proxmox VE 9** 且**保持独立单节点**，不要强行加入 PVE Cluster（避免以后按需关机省电时拖垮集群 Quorum 仲裁）。
- **核心负载划分**：
  1. **按需 Windows 10/11 VM**：替代 2011 老 Mac mini 双系统，平时关机零负载，需要时通过 PVE noVNC/RDP 秒开并支持快照回滚；
  2. **可选 PBS（Proxmox Backup Server）VM**：后端通过 NFS 挂载 `unit-nas-01:/volume1/backups/pve-vzdump`，接管 `exec-host-01`（UM870）与 `285h-01..03` 的去重增量备份；
  3. **重型编译/容器/PCIe 直通沙箱**：双路 80 条 PCIe 通道可隔离直通独立显卡、万兆网卡或 HBA 卡，宿主机保持纯净。
- **双路 2×18C/36T 硬件避坑清单**：
  - 优先选 **E5 v4**（14nm，如 2686 v4 / 2697 v4 / 2696 v4）而非 v3（22nm），同核心下发热和待机功耗低一档；
  - 双颗 18 核满载功率高，务必插满主板**双 8-pin CPU 供电**、选用 **750W+ 品牌电源**并强化主板 **VRM 散热风道**；
  - **内存双 NUMA 对称插满**（推荐 8×16G=128G 或 8×32G=256G DDR4 ECC RECC），建大规格 VM 时开启 `NUMA`；
  - 开启 **WOL 远程唤醒**（配静态 IP `192.168.77.36/24`、网关 `192.168.77.1`），按需开机以控制电费（待机约 90–130W）。

### 3. 两台 2011 Mac mini（`unit-bot-09` / `unit-bot-10`）
- 最小化 Debian 13 装完后从 MBP 分发 [`onboard-unit-linux.sh`](../tools/onboard-unit-linux.sh) 并运行：
  ```bash
  # unit-bot-09 示例
  sudo bash /usr/local/bin/onboard-unit-linux.sh \
    --hostname unit-bot-09 --ip 192.168.77.29/24 --gateway 192.168.77.1 --macmini-power-on-ac

  # unit-bot-10 示例
  sudo bash /usr/local/bin/onboard-unit-linux.sh \
    --hostname unit-bot-10 --ip 192.168.77.41/24 --gateway 192.168.77.1 --macmini-power-on-ac
  ```
- 将脚本输出的 `[[host]]` 模板并入 [`hosts.toml`](../inventory/hosts.toml)，再跑 `make gen && make check && make test` 即完成纳入。

### 4. 单位国产化电脑（不入 Tailnet · MBP 双网卡直访本地非密办公 Agent）
- **保留原厂信创 OS（银河麒麟 / 统信 UOS）**：不格盘重装，保证国产显卡/网卡/ACPI 驱动稳定，并严格遵循 [`W4-04.md`](ARCHITECTURE-V6/v6.1-package/workpacks/W4-04.md) 合规边界：
  1. **零 Tailnet / 零跨网桥接**：不装个人 Tailscale、不纳入 `hosts.toml` 跨站采集、不在上面存放个人 SSH 私钥或同步私人库；单位国产电脑保持**单网卡接入单位办公网**。
  2. **MBP 保持不转发**：访问端（随身 MBP `infer-01`）实测已关闭内核转发（`net.inet.ip.forwarding: 0`、`net.inet6.ip6.forwarding: 0`），**仅作为工作站经办公网网卡（如 `en11`）主动发起访问，绝不充当路由或 NAT 跳板**。
- **双网卡下的合规访问架构（二选一，首选方案 A）**：
  - **方案 A（首选 · SSH 本地端口转发）**：
    - 单位电脑上的轻量级非密办公 Agent / MCP 工具**仅监听 `127.0.0.1:<port>`**（办公局域网内任何其他同事机器都扫不到端口）；
    - MBP 通过自身办公网口发起 SSH 隧道本地访问：`ssh -N -L <local_port>:127.0.0.1:<port> <user>@<office_ip>`；
    - 全程加密且免暴露 HTTP 端口，工作完断隧道即断开。
  - **方案 B（备选 · 无 SSH 时绑定办公网卡 IP）**：
    - 若单位电脑不允许开 SSH，则办公 Agent 绑定在**单位办公网 IP `<office_ip>:<port>`**，必须同时启用**强 Bearer Token 鉴权** + 本机防火墙规则（`ufw`/`iptables` 仅放行 **MBP 的办公网 IP** 访问该端口，拒绝同网段其他来源）。
- **工具选型约束**：仅安装开源/本地非密办公效率工具（文档格式转换、表格处理、模板生成、纯公开检索辅助），不触发单位数据外发或跨境回传。
