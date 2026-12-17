# fd7790f 提交信息与实际 diff 出入说明（2026-12-17）

> 状态：C（已确认，只读核验）。本件为 append-only 留痕，**不 amend 他轨提交、不改写原文**。

## 背景

他轨提交 `fd7790f`（作者 xiamingxing，2026-12-17 15:00:32 +0800，标题「ssot(models): MBP清理批次12处订正(9件去mbp/Coder-Next primary转u02/Embedding+u03/Qwen4入库)」）修改了 `tools/model_fleet/ssot/models-inventory.yaml`。经创造者授权（A 方案），由本会话代为 push 该提交并将清理前的 `.bak` 留底入仓。

## 核验结果（commit message 自述 vs 实际 diff）

| 项 | commit message 自述 | 实际 diff（逐行核验） | 判定 |
|---|---|---|---|
| 去 `mbp` | 「9 件去 mbp」 | **10 处** hosts 去掉 `mbp` | message 少报 1 处 |
| 新增 `mbp` | 未提及（归入「清理」总述） | **2 处** hosts 新增 `mbp`（`unit-mac-04`→`unit-mac-04,mbp,unit-mac-02` 等） | message 漏报这 2 处新增登记 |
| Coder-Next primary | 「primary 转 u02」 | 1 处 `primary: mbp`→`primary: unit-mac-02`（该模型 hosts 同步去 mbp） | 一致 |
| Embedding+u03 / Qwen4 | 「入库」 | 对应上述 2 处新增 `mbp` 登记 | 描述笼统但未捏造 |

净效果：文件内含 `mbp` 的行由 14 → 6（净减 8 = 去 10 + 增 2），模型总数 63、`unit-nas-01` 覆盖 52 均不变；`fleet.py ssot-check` 双副本对账 **OK**。

## 处置

- commit message 把「10 去 + 2 增 + 1 primary 转移 = 13 处 hosts/primary 变动」概括为「12 处订正 / 9 件去 mbp」，属描述不精确，**非内容错误**：实际 diff 与「MBP 清理」方向一致，无越权改动。
- 按 append-only 纪律保留原提交信息与原文，不 amend、不改写；本件记录精确口径供后续审计。
- 清理前副本 `tools/model_fleet/ssot/models-inventory.yaml.bak-20261217-mbp-cleanup`（24 行差异，mtime 14:58:48Z）按仓库 `.bak` 入仓惯例留底，便于回溯清理前状态。
