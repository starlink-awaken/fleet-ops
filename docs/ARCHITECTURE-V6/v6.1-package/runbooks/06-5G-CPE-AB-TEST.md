# RUNBOOK 06｜5G 1000M 路由器 A/B 验证与切换

**不要直接替换正在承载远程管理的路由器。** 先测旧/新 CPE 在相同运营商信号、位置与负载下：上下行吞吐（至少3时段）、P95 RTT、jitter、packet loss、长连接、CGNAT/IPv6、DNS、Tailscale direct/relay、流量限速阈值与端口速率。

预备旧 CPE 配置/线序快照，检查新 CPE 是否为蜂窝 5G 还是 5GHz Wi-Fi 标称。生产窗口先隔离试运行、评估内网 DHCP/NAT 冲突，再小范围切换；不允许无许可的端口映射/UPnP/企业静态 IP 绑定。切换后 24–72h 观测；恶化快速回退旧 CPE。记下是谁批准的、恢复操作和外网 IP 变动对远程入口影响。
