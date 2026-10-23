# 把基线推到 Linux 机器

> 状态:role 已写好,**尚未对任何机器运行**。按下面顺序,一次一台。

## 前置

1. 不需要永久安装 Ansible,临时环境即可(role 只用内置模块,无需额外 collection):`uvx --from ansible-core ansible-playbook …`。
2. 清单已生成:`generated/ansible_inventory.ini`。`ansible_host` 是 **ssh 别名**,怎么连(密钥、ProxyJump)完全由运行 Ansible 的那台机器的 ssh 配置决定。目前只有 MBP 能到实验网,所以现在从 MBP 运行;hub 接管后需要把 hub 的公钥分发到 lab 机器,并 Include `generated/ssh_config.fleet`。
3. 连接用户:实验网机器(bot-01..05、um870)已验证是 **root + 密钥登录、没有 sudo**(`PermitRootLogin prohibit-password`)。清单里 `ssh_user = "root"` → 生成的 Ansible 清单带 `ansible_user=root`,playbook 对 root 不提权。vm-code-01 / vm-browser-01 的登录方式尚未验证,先 `ansible -m ping` 再说。

## 演练 → 应用

```sh
cd ansible
ansible-playbook playbooks/base.yml --check --diff -l bot-02   # 只看会改什么
ansible-playbook playbooks/base.yml -l bot-02                  # 应用到一台
ansible-playbook playbooks/base.yml --check --diff -l bot-02   # 第二次应当零变更(幂等)
```

确认无误再扩大到 `-l zone_lab`。**不要一次全推**。

## 默认行为(保守)

- 装 chrony、unattended-upgrades、prometheus-node-exporter 等基础包。
- node_exporter **只监听 127.0.0.1:9100**,不对 LAN 开放。
- journald 持久化,上限 500M。
- **不改 sshd**(`base_ssh_harden: false`)。确认每台机器都能密钥登录后,再逐台 `-e base_ssh_harden=true`;role 内置 `sshd -t` 校验与失败回滚。

## 回退

role 只写这几处:`/etc/apt/apt.conf.d/20auto-upgrades`、`/etc/systemd/journald.conf.d/fleet-ops.conf`、`/etc/default/prometheus-node-exporter`、`/etc/motd`、可选 `/etc/ssh/sshd_config.d/10-fleet-ops.conf`。删掉对应文件并重启服务即可。
