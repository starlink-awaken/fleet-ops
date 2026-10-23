# rb-001 LaunchAgent 重启后不再加载(LimitLoadToSessionType=Background)

**发现**:2026-10-23,Studio 的 `com.local.work-agent.studio-health` 自 10-20 17:34Z 起不再运行,`health-latest.json` 停更两天,没有任何告警。

## 症状

- `launchctl print gui/$UID/<label>` → `Could not find service`
- plist 文件存在,日志在某个时间点之后不再增长
- 同机其他 agent 正常

## 根因

plist 里带 `LimitLoadToSessionType = Background`。这类 agent 只会在**非图形(后台)会话**加载。机器重启后有人登录了图形桌面(`who` 里有 `console`),该 agent 就永远不会加载。

另外,该 plist 是**手工改过的**:官方安装器 `ops/studio/install-monitor.py` 生成的内容既没有这个键,也没有 `WORK_AGENT_BACKEND_HEALTH_URL` 环境变量——线上配置与仓库生成逻辑已漂移。

## 修复

```sh
cp -p ~/Library/LaunchAgents/<label>.plist ~/backup/
/usr/libexec/PlistBuddy -c 'Delete :LimitLoadToSessionType' ~/Library/LaunchAgents/<label>.plist
launchctl bootstrap gui/$UID ~/Library/LaunchAgents/<label>.plist
```

验证:`launchctl print gui/$UID/<label>` 出现 `runs = 1`、`last exit code = 0`,且回执时间戳更新。

## 预防

- `config/heartbeats.toml` 声明 `studio-health`,以回执文件 mtime 当心跳;"从未出现 / 超时"都会 crit。
- 待办:让安装器与线上 plist 对齐(把端口环境变量写进安装器),消除漂移。

## 同类检查

`for p in ~/Library/LaunchAgents/*.plist; do /usr/libexec/PlistBuddy -c 'Print :LimitLoadToSessionType' "$p" 2>/dev/null && echo "$p"; done`
