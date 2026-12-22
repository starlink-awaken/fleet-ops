# ts_proxy_watchdog 超时失败诊断（2026-12-17）

## 结论（C，已确认）

`test_ts_proxy_watchdog.py::WatchdogBehaviorTests::test_health_codes_pass_and_clear_failure_counter`
的 `subprocess.TimeoutExpired: ... timed out after 120 seconds` **不是测试或产品代码缺陷**，而是
**跑全套测试时并发施加外部负载**导致的系统级超时。干净环境下全套稳定全绿。

## 决定性对照实验

| 场景 | 全套耗时 | 结果 |
|---|---|---|
| 失败那次：后台跑 pytest 全套，**同时**前台并发执行大量 SSH 探测、反复跑 pytest 子集、curl 等命令 | 384s | 1 failed（watchdog 120s 超时），1608 passed |
| 本次：后台跑 pytest 全套，**期间不做任何其他命令**，纯等待 | 194s | **0 failed，1609 passed**，557 subtests passed |
| 单独跑目标测试 ×3 | 3.1~3.6s | 3/3 pass |

失败测试单独跑仅需 ~3 秒，其中每次 `_run`（执行一次 watchdog 脚本）约 0.3 秒；
`timeout=120` 是正常耗时的 **~40 倍余量**。只有在系统负载翻倍（384s vs 194s，近 2 倍）的
极端并发下才会触发。失败时 stdout/stderr 全空、returncode=-9（被 SIGKILL），是 bash 进程
在高负载下启动/调度被拖死的特征，与脚本逻辑无关。

## 排除项（已逐一核查）

1. **脚本无 sleep/hang 源**：`tools/ts_proxy_watchdog.sh` 全文 473 行，无 `sleep`、无重试等待循环；
   唯一的 `TIMEOUT_SEC` 只传给 curl 的 `--max-time`。
2. **外部命令已全部 fake**：测试用 `_FakeWatchdogEnv` 把 `systemctl`/`curl`/`date`/`logger`/`wg`
   替换为纯 bash 假实现，无真实网络/系统日志调用（FAKE_LOGGER 注释明确：macOS logger 负载高时
   会阻塞，已换空实现）。
3. **非测试顺序依赖**：干净全套多次运行均全绿；单独跑该文件/该类也全绿。
4. **非本次改动引入**：watchdog 测试与脚本自始至终未被本会话任何提交触碰；本会话改动仅涉及
   `collect.py`/`thresholds.toml`/`probes.d/*`/`collab_engine.py`/模型舰队文档。

## 操作纪律（根因规避）

**跑全套测试期间不得并发执行其他重活**（SSH 批量探测、反复跑子集 pytest、curl 压测、编译等）。
全套测试本身约 3 分钟，并发命令会使其耗时翻倍并把带 `subprocess timeout` 的慢测试拖到超时，
产生"幽灵失败"。这条与"评测窗口内禁跑编译等 CPU 重活"是同一类纪律。

## 状态

无需代码修复。干净环境全套 1609 passed / 0 failed 即为真实基线。
