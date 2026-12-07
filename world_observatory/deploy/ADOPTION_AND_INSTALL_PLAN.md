# World Observatory V0.2 正式采纳、版本化与受管部署方案（B3-01）

- **状态**：`CANDIDATE_ADOPTION_PACKAGE_PENDING_FINAL_APPROVAL`（严格未安装 `~/Library/LaunchAgents/`，未替换任何历史入口，未新增 V0.3 功能）
- **基线工作树**：`/Users/xiamingxing/Project/fleet-ops-worktrees/agy-track-b-round2-v02`（分支 `agy/track-b-world-observatory-v02` @ `3ab9e408c802771bc39550763ad292115b4e0725`）
- **已闭环全部评审阻断**：R1 集成评审 7 项 + R2 复审 2 项 + Primary Coordinator `TASK-0447BAE6` (`018`) 2 HIGH + 2 MEDIUM = **13/13 全部闭环**。

---

## 1. 产品归属与四层非竞争定位

| 入口 / 组件 | 端口 | 职责定位 | 读写权限边界 |
|---|---|---|---|
| **World Observatory V0.2** | `127.0.0.1:18634`（待批正式端口） | 创造者统一世界语义读面（A–F 六视图 + 7 态诚实语义 + 8 字段决策卡） | **严格只读 GET-only**；`POST/PUT/PATCH/DELETE/OPTIONS/HEAD` 全返 `405`；非本机 `Host` 返 `421`；上游 KOS/Agora/Cockpit URL 强制数字回环 `127.0.0.1` / `::1` |
| **HawkUI-Fleet** | `127.0.0.1:3000` | 物理节点、网络与服务底层实时采集与诊断面（36 节点权威数据源） | 独立既有生产/监控组件，Observatory 仅只读中继 |
| **OMOStation Cockpit** | `127.0.0.1:8090` | eCOS 内核治理、任务与底层驾驶舱 | 独立既有治理组件，Observatory 仅只读探测健康与陈旧度 |
| **Creator Lab** | 无监听端口（本地 CLI） | 物理分离的 opt-in 本地 8 阶段研究工作台 | 强制 `--allowed-root` 显式沙箱目录 + 阻断 `.omo/`/`LIFEOS/`/`kos.sqlite`，**绝不挂入 Observatory HTTP 路由** |

---

## 2. 历史入口（`18629` / `18631` / `18633`）归属与非破坏性迁移矩阵

依据 B3-01 纪律，**不提前移除任何旧入口配置或历史代码**，先明确归属与迁移路径：

| 入口 | 当前实测状态（2026-12-06 20:40 CST） | 历史归属与依赖 | 迁移策略（须创造者+Codex 审批） |
|---|---|---|---|
| `127.0.0.1:18629` | `MISSING`（Connection refused） | 历史 O1–O8 观察台预览入口（`round4` 阶段临时进程，依赖封存 `INF-026` rollup） | 保留其封存证据与路由规范只读归档；由 World Observatory View F 继承 `INF-026` 封存摘要，获批后标为 `DEPRECATED_HISTORICAL` |
| `127.0.0.1:18631` | `MISSING`（Connection refused） | 历史 Track-B 协作面板（Grok/Track-B 早期 `desk.json` 候选，未采纳） | 保留历史目录不删；由 World Observatory View C（Mission Control）完整承接跨 Agent 邮箱对账与 DAG 投影 |
| `127.0.0.1:18633` | `200 OK`（R1 冻结工作树只读预览） | Round 1 冻结快照（`14/14` SHA-256 完好，已知存在 R1 评审 7 项缺陷，标为 `BLOCK`） | 仅作历史对照；待 V0.2 正式纳管后优雅停机并保留只读归档 |
| `127.0.0.1:18634` | `200 OK`（R2/R3 候选工作树只读预览） | **V0.2 候选主交付**（已闭环全部 13 项评审发现） | 经 Primary Coordinator 复审 + 创造者最终签发后，打包至不可变版本目录并由受管 LaunchAgent 启动 |

---

## 3. 版本化与不可变发布包方案（解决 `TASK-0447BAE6 MEDIUM-1`）

**严禁将常驻 LaunchAgent 指向未提交的可变 Git Worktree。** 正式采纳须按以下两步执行：

1. **Git 正式版本化（须 Primary Coordinator 授权后执行）**：
   - 将 `world_observatory/`、`creator_lab/`、`tests/test_world_observatory_agy.py`、`tests/run_readonly_checks.py`、`tests/live_acceptance_probe.py` 通过审核后的提交合入获准分支并打不可变发布标签（如 `world-observatory-v0.2.0`）；
   - 生成不可变只读发布目录：`/opt/world-genesis/releases/world-observatory-v0.2.0/`（文件权限 `chmod -R a-w`），并校验 `SHA256SUMS` 100% 匹配。
2. **受管 LaunchAgent 安装（须创造者最终签发后执行）**：
   - 模板源文件：`world_observatory/launchd/com.worldgenesis.observatory-v02.plist.template`（当前已显式标注 `NON_INSTALLABLE_UNTIL_VERSIONED_RELEASE_AND_APPROVAL` 且通过 `plutil -lint`）；
   - 安装时将 `WorkingDirectory` 从占位路径替换为不可变发布目录 `/opt/world-genesis/releases/world-observatory-v0.2.0` 并移除 `XWorldGenesisTemplateStatus` 标记；
   - 最小权限运行参数：`UserName=xiamingxing`（避免 `P04-FLEET-001` 记录的 root/UID 漂移）、`Umask=63`（仅属主可读日志）、显式 Python 3.13 虚拟环境（规避 `cpython-315` ABI 不兼容）、严格 `127.0.0.1` 回环；
   - 日志留存：`/Users/xiamingxing/.local/state/work-agent/world-observatory-v02/{stdout,stderr}.log`（保留原始失败记录）。

---

## 4. 独立生命周期、健康检查与一键回退清单

- **独立健康探针**：`curl -fsS http://127.0.0.1:18634/api/observatory/health` 必须返回 `{"status":"ok","version":"0.2.0-agy-candidate","read_only":true,"bind_host":"127.0.0.1","code_sha256":"<64-hex>"}`。
- **会话脱离验证**：已在隔离沙箱经 `world_observatory.service_ctl rehearse` 实测 4/4 步骤（detached 启动 → 健康探针+SHA256 → `SIGKILL` 崩溃检测与自动拉起 → 优雅停止）。
- **一键回退**：
  ```bash
  launchctl bootout gui/$(id -u)/com.worldgenesis.observatory-v02
  rm -f ~/Library/LaunchAgents/com.worldgenesis.observatory-v02.plist
  ```
- **创造者实际试用与反馈门禁**：访问 `http://127.0.0.1:18634/world.html` 并在 `genesis-collaboration/status/track-b-agy-creator-brief-trial-feedback-template-20261206.md` 记录真实试用意见；**未获创造者反馈前绝不代签“正式采用”**。
