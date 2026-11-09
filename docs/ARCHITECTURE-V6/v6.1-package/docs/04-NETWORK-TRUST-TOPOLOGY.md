# 04｜网络、信任域、身份与跨域访问矩阵

## 网络策略
- 不用“家庭/单位地点”替代**信任域**：`HOME`（家人/IoT）、`LAB`（单位个人实验设备）、`ORG`（企业管理资源）、`CLOUD`（VPS），另 `DEV/STAGING/PROD` 为运行环境标签。
- 默认跨域拒绝；权限按 *source identity + service identity + action + data classification + approval + expiry* 组合。只给必要服务 API，不要互通整网 SSH/RDP/NFS。
- Tailscale/Tunnel 只是传输，不替代 OMO admission 与数据级授权。云出站不可静默外发家庭/办公敏感数据；云返流量只经受控入口。
- LAB 内管理平面与 Bot/生产服务需要网段、主机防火墙或等效 ACL 隔离；企业 UOS 的连通与自动化必须遵守管理单位许可。

## 首期推荐方向性流量（待审批）
| 源 → 目标 | 目的 | 默认结果 | 开通前置 |
|---|---|---|---|
| HOME M6 → LAB Cockpit/Task API | 查询经授权跨域任务/状态 | DENY | 仅精确服务、身份和短期授权 |
| LAB Worker → LAB OMO/Agora | 已批准工作领取、能力检索 | ALLOW_CANDIDATE | mTLS/节点身份+lease+单写策略 |
| LAB App → UM870 数据库 | 属主服务数据访问 | ALLOW_CANDIDATE | 受控用户+schema权限+备份 |
| LAB Studio B → CLOUD 模型 | 根据分类显式升级 | DENY | 数据出口审批+预算+脱敏证据 |
| LAB → ORG UOS | 办公动作/资料 | DENY | 明确书面许可+最小接口+可撤销凭据 |
| HOME IoT → LAB | 家庭设备命令 | DENY | 家庭本地处理为优先 |
| CLOUD VPS → LAB | 外部 webhook/探测 | DENY | 反向受控入口，不开放全域 |
| LAB Backup → 受控离线 HDD | 加密归档 | DENY until approved | 指定密钥管理与恢复演练 |

## 5G CPE 替换验收
先记录新旧型号、蜂窝制式与 5GHz Wi-Fi 的区别、WAN/LAN 端口真实速率、运营商上下行/流量套餐、CGNAT/IPv6、DNS 和 Tailscale NAT 穿透；至少 3 个时段对比带宽、P95 RTT、抖动、丢包、Tailscale direct/relay 比率、长传/备份稳定性。配置可回滚并保留旧 CPE，绝不“插上即换”。

## 交换与物理
现有 8 口交换机可级联扩展，但上联成为瓶颈；2.5GbE 升级应由 NAS/Studio/285H 的真实大文件吞吐瓶颈触发。机柜关注热量、走线、风道、防尘、UPS 与临时硬盘搬运；远程供电/重启权限不得交给普通 Bot。
