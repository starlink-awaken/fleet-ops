# rb-004 Studio 重启与 FileVault

**问题:** Studio 是常驻推理节点,FileVault 开着。断电或意外重启后,机器会停在 FileVault 解锁界面,**不输入密码就不会登录,LaunchAgent(oMLX、magpie、fleet-ops)全部不会起来**。`pmset autorestart=1` 只能让机器通电后自动开机,过不了解锁界面。

**取舍:** 保持 FileVault(磁盘加密)优先于无人值守恢复。要无人值守恢复就只能关 FileVault,这是用户的决定,默认不动。

## 计划内重启(系统更新、维护):用 authrestart
`fdesetup authrestart` 会在重启时一次性带过解锁,重启后自动登录并拉起 LaunchAgent。需要 sudo 和 FileVault 用户的密码,**由用户本人在 Studio 上执行**:

```bash
sudo fdesetup authrestart
```

重启后核对:`launchctl list | grep -E "omlx|magpie|fleetops"`;`curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/v1/models`(200);SwiftBar 菜单栏应恢复。

## 意外断电后
1. 看 SwiftBar / 推送:Studio 会表现为 `control-01` 与 `infer-01` 视角下的 `studio-01` down。
2. 需要人到机器前(或通过屏幕共享/KVM)输入 FileVault 密码。
3. 登录后按上面的核对清单确认服务。

## 可选改进(需用户决定)
- 加一个小 UPS,把"意外断电"变成"有序关机"。
- 若更看重自动恢复而非磁盘加密,再评估关闭 FileVault。
