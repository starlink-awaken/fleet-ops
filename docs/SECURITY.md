# 安全约定

## 仓库里可以有什么

- 机器名、角色、tier、zone、tailnet 名/IP(100.x)、实验网内网 IP。
- `ssh_key` 字段**只是 `~/.ssh/` 下的文件名**,不是密钥内容。

## 仓库里不能有什么

密钥、token、口令、webhook 地址、推送 URL、SSH 私钥、全局 IPv6 地址、完整 machine-id。`tests/test_no_secrets.py` 会扫描并失败。

仓库是私有的,但这不是放宽的理由:内容一旦进入 git 历史就很难彻底清除,且仓库可能被转为公开或被协作者克隆。

## 凭据在哪

| 东西 | 位置 | 说明 |
|---|---|---|
| 推送通道命令 | `~/.config/fleet-ops/channels.toml` | 以 argv 方式执行,不经 shell |
| 看门狗推送 URL | VPS 上的 `~/.fleet-ops/push-url` | 只在 VPS 本机 |
| API key 等 | macOS 钥匙串(`secretctl`) | 沿用现有体系 |
| Tailscale auth key | 只在目标机器上本地使用 | 不经过我、不进仓库 |

## 外部探测的边界

`v6_exposure.py` 只从**自己的 VPS** 去连**自己的机器**,不把地址发给任何第三方扫描服务。

## 变更纪律

- 对任何机器的改动:先 `--check`/备份,再应用;一次一台。
- 放宽安全的开关(如 `base_ssh_harden`)默认关闭,逐台确认密钥登录可用后再开。
- 沿用红线:SSH 私钥、macOS defaults、magpie 域不进同步。
