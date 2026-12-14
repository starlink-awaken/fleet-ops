# fleet-gateway 自助部署（unit-net-01）

## 为什么有这个目录

`unit-net-01` 上 nginx 以 **root** 运行，`/etc/nginx/conf.d` 是 `root:root 755`，
`nginx -t` 与 `systemctl reload nginx` **都必须 root**。而 `ops` 用户的 sudo 需要密码，
于是每次改网关配置都要人介入——这不是长久之计。

这个目录把"改配置"和"用 root 校验+重载"拆开：
**任何人（含运维中枢）只写普通文件，root 的 timer 负责校验与生效。**

## 一次性安装（需要 sudo，只需一次）

```bash
sudo bash /home/ops/gateway/install.sh
```

安装后做的事：

| 组件 | 作用 |
|---|---|
| `/home/ops/gateway/fleet-gateway.conf` | **暂存区**，ops 可写，无需 root |
| `/usr/local/sbin/fleet-gateway-reload` | 校验 + 安装 + 重载 + 回滚 |
| `fleet-gateway-reload.timer` | 每分钟跑一次，**有变更才动作** |

## 之后怎么部署（不再需要 sudo）

```bash
# 从任意位置（运维中枢）
scp fleet-gateway.conf ops@100.127.82.84:/home/ops/gateway/fleet-gateway.conf
```

60 秒内自动生效。或者用仓库里的封装脚本：

```bash
tools/deploy-gateway.sh            # 上传 + 轮询直到生效
tools/deploy-gateway.sh --status   # 看状态
tools/deploy-gateway.sh --rollback # 回滚（需 root 时给出提示）
```

## 安全边界（最重要）

流程是 **拷贝 -> `nginx -t` -> 通过才 reload**：

```
暂存文件变化
   ├─ 备份当前生效配置
   ├─ 拷贝到 /etc/nginx/conf.d/fleet-gateway.conf
   ├─ nginx -t
   │    ├─ 通过 -> systemctl reload nginx  （记录 hash）
   │    └─ 失败 -> **立刻恢复备份**，不 reload，nginx 继续跑旧配置
   └─ 全流程写 /var/log/fleet-gateway-reload.log
```

- **写错配置不会把站点弄挂**——校验失败就回滚，reload 根本不发生。
- 只处理 `fleet-gateway.conf` 一个文件，不碰 conf.d 下的其他配置。
- `last-good.conf` 供 `--rollback` 一键恢复。

## 为什么不直接改 /etc/nginx/conf.d

因为那需要 root。也考虑过**符号链接**到 `/home/ops/gateway/`，但 Ubuntu 的 AppArmor
只放行 `/etc/nginx/**`，链接目标可能被拒；拷贝方式没有这个风险，回滚也更直接。

## 查看与排障

```bash
/usr/local/sbin/fleet-gateway-reload --status
tail -30 /var/log/fleet-gateway-reload.log
systemctl list-timers fleet-gateway-reload.timer
```
