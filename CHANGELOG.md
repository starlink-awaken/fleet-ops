# 变更日志

本文件遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 格式，按时间倒序记录仓库级重要变更。条目提炼自 `git log`，完整历史以提交记录为准。

## [未发布]

### 新增
- `feat(heartbeat)`：新增 `mbp-route` 探针——control-01 每 2 分钟判 MBP(infer-01) 是否 tailscale ping 通且 TCP 22 可连，通才写心跳，900s 无心跳告警；配合 MBP 端 `route-guard` 默认路由自愈守护与 `mbp-lan` 带外 SSH。`docs/RUNBOOK-troubleshooting.md` 补第 8 案（2026-12-17 MBP 多网卡丢默认路由致 tailscale 掉线）。
- `feat(hawkui)`：运维中枢聚合 + 产品入口目录 + 可访问性与窄屏收尾（PR #85）——tablist/panel ARIA 关联、键盘 `←`/`→`/`Home`/`End` 平移焦点、420px 响应式重排；`/api/ops-center` provider 局部降级（firing 明细整批校验，畸形即 UNKNOWN）；`read_state` 拒绝非严格可序列化快照（NaN/Infinity 指标会让浏览器 JSON.parse 整份失败）。

### 修复
- `fix(hawkui)`：真实浏览器 320px 验收发现并修复管理页网格/表单最小内容宽度导致的横向溢出；≤420px 表单改为标签与控件逐行排列。同时补暴露 `productEntriesStale` 给 Vue 模板，修复目录过期说明不渲染（此前只有逐项小字标注）。Chrome/Playwright 已在 320/375/420/768/1280px × 5 个 tab 验证无溢出、无脚本异常。
- `fix(hawkui)`：状态真实性收口（PR #85）——未知/过期快照不再渲染「0 条待处置」「0 台命中」或空白数字，一律「未知」/「—」；产品入口目录过期时**保留导航链接**并逐项标注（此前 v-else-if 链吞掉链接列表）；center 失败路径沿用最新已应用成功时间戳，不再回退到请求开始时的旧值；watcher 广播去重剥离每主机派生时龄，5s 周期重查不再造成全量 WS 洪泛。
- `fix(probe)`：`fleet_service_probe` 的 `can_probe` 恢复注册表真实口径（serve|native|none）——此前把全部 19 个 `expose=serve` 服务判为不可探测，守护启动即崩；常驻模式改为先绑监听再后台刷新，首轮刷新失败不退出进程。
- `fix(makefile)`：`make test` 与 `.github/workflows/ci.yml` 两条测试命令逐字对齐（统一走 `--with-requirements requirements-dev.txt`，依赖只从唯一声明处取）；补回 README 承诺但缺失的 `make test-pytest` 目标。此前 Makefile 只有 unittest 一步、`--with` 手工列依赖，与 CI/文档三方漂移。
- `fix(test)`：crontab 清单钉住快照 20→21——他轨 `74695d2` 新增 `backup-bundles`（每日 03:17 bundle 备份+verify）并清掉两条重复，未同步测试断言；按 append-only 注释纪律更新并写明原因。全套 1592 tests 全绿。

### 治理审计（只读）
- 全仓 207 个 markdown / 120 条相对链接：断链 0；README 引用的 9 个 `tools/*.py` 与 6 个 `docs/*.md` 全部存在。

## [2026-12-17]

### 新增
- `feat(backup)`：每日 bundle 备份 + 轮换 + verify；清理 crontab 重复条目（74695d2）。
- `feat(model-fleet)`：SSOT 双副本漂移防护——`ssot-check` 命令 + health 集成 + 7 项单测，并加固负载敏感测试超时（a1e5b4d）。

### 修复
- `fix(registry)`：SSH 可达性探测改用跨 shell 的 exit 0，修复 cmd.exe 主机恒判不可达（4dd7b92）。
- `fix(registry)`：`port_on_tailnet` 超时与异常归为不可达，消除全量 `--check` 的 `TimeoutExpired` 中断（df33be4）。
- `fix(registry)`：`ssh()` 固定 UTF-8 并以替换符解码，消除全量 `--check` 的 `UnicodeDecodeError` 中断（c5b666f）。
- `test`：依赖前置检查——缺 pytest 时给出安装提示而非伪装成代码错误（19b9524）。

### 文档与治理
- `feat(registry)`：B15 未登记服务补登 5 组（ops-origin / code-server / lm-studio-home / ollama+embed / pbs-api）（83e0601）。
- `docs(model-fleet)`：SSOT 双副本漂移回写留痕——阶段2 nas-01 登记漏回权威副本 51 条已补，两副本全字段对账差异=0（3841b71）。
- `docs(evidence)`：`90ad94b` 构成说明追加拆分订正——旧哈希已被 `4d602a7` + `83e0601` 取代，外部系统引用检查无活跃引用（9984081）。
- **项目治理**：补齐 `LICENSE`（专有声明）/ `CONTRIBUTING.md` / `SECURITY.md` / `.editorconfig` / `.gitattributes`，修复 `.gitignore` 漏忽略 `.pytest_cache/`。
