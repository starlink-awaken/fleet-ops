# 把基线推到 Linux 机器

> 状态:role 已写好,**尚未对任何机器运行**。按下面顺序,一次一台。

## 前置

1. 在 hub(mini)装 Ansible:`brew install ansible`(以及 `ansible-galaxy collection install community.general`)。
2. 清单已生成:`generated/ansible_inventory.ini`。lab 机器经 `ProxyJump bot-01`(上线网关前,bot-01 本身走 LAN,需要从实验网内的机器发起)。
3. 确认连接用户:调研时在 bot/um870 上**未找到 `sudo`**,可能是 root 登录。先试:
   ```sh
   cd ansible && ansible linux -m ping -l bot-02
   ansible linux -m command -a 'id' -l bot-02
   ```
   若是 root,在 `ansible.cfg`/清单里设 `ansible_user=root` 并去掉 playbook 的 `become`;若是普通用户,需要装 sudo 并配置免密。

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
