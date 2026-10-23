# rb-003 在 ssh / Claude Code 里写不进钥匙串("User interaction is not allowed")

**发现**:2026-10-23,把网关密钥从明文迁入钥匙串时,`security add-generic-password` 在我的 shell 里失败:
`SecKeychainItemCreateFromContent (<default>): User interaction is not allowed.`

## 根因

macOS 把进程分在不同的 **会话域**。`launchctl managername` 看得到:

| 域 | 谁在里面 | 钥匙串 |
|---|---|---|
| `Aqua` | 图形登录后的 `gui/<uid>` LaunchAgent、你自己打开的终端 | 登录钥匙串已解锁,可读写 |
| `Background` | ssh 会话、Claude Code 的 shell、部分后台进程 | **访问不到**已解锁的钥匙串 |

所以"在 ssh 里能 `find-generic-password`"不是可靠假设,而 keepwarm 这类 LaunchAgent(`gui/501`,Aqua)却能读到。

## 做法

需要**写**钥匙串、或要验证"定时任务能不能读到"时,用一个一次性 LaunchAgent 在 `gui/<uid>` 里执行:

```sh
launchctl bootstrap gui/$UID /path/one-shot.plist   # RunAtLoad,日志写到文件
sleep 6; cat /path/one-shot.log                       # 日志里 session=Aqua 才算数
launchctl bootout gui/$UID/<label>; rm /path/one-shot.plist
```

读写和验证必须在**同一个域**里做:在 Aqua 里读回校验通过,才说明 keepwarm(同在 Aqua)将来读得到。

## 约定

- 脚本取密钥的顺序:环境变量 `MAGPIE_GATEWAY_KEY` → 钥匙串 `fleet-ops/magpie-gateway`;**都取不到就明确报错/跳过**,不要带着空密钥去请求。
- 取密钥放在**用到时**,不要放在模块加载时:否则 `--help` 这类不需要密钥的命令在 ssh 里也会失败(这次迁移 `studio` 命令时踩过)。
- 密钥写入走 `security -i` 的 stdin,不要放进 argv(`ps` 看得到)。
- 日志只打指纹(sha256 前 8 位),不打值。

## 遗留(需要人工)

迁移后,明文仍存在于 Claude Code 自己的产物里:某个子代理会话记录(`~/.claude/projects/**/subagents/*.jsonl`)和 shell 快照(`~/.claude/shell-snapshots/*.sh`)。这些不应由自动化改写。**建议轮换该网关密钥**——它既然在会话里以明文出现过,脱敏只是治标。轮换属于 magpie 域,由你操作。
