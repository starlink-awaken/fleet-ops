# ADR-0005 lab-gw 不放在 bot 机器上

状态:采纳(2026-10-24)。修订 ADR-0002 中"拟 bot-01"的部分。

## 背景
ADR-0002 把实验网唯一出口暂定为 bot-01。用户的意见:bot 机器应专心干 bot 该干的活,不要兼任网关。

## 决定
- bot-01 退回普通 worker(T2)。
- lab-gw 改为 um870 上的专用 LXC `lab-gw-01`(清单里 `status = "proposed"`,不进 ssh/ansible/采集,上线后改 active)。
- 原则不变:只有 lab-gw 入 tailnet,ACL 默认拒绝,不开放式通告子网。

## 后果
- 网关与业务隔离,重装/故障互不拖累;LXC 资源占用很小。
- 网关寄生在 PVE 上:um870 故障时实验网同时失联(它本就是 T0,监控已按 T0 处理)。
- 上线需要:实验网恢复外网、用户同意在 PVE 上建 LXC、用户在 Tailscale 管理台建 ACL 与 auth key。
