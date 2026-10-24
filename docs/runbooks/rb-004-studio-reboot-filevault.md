# rb-004 Studio 与 FileVault

**决定(2026-10-24,用户选择):关闭 FileVault**,换取断电/意外重启后的自动恢复。

## 为什么
FileVault 开着时,重启后停在解锁界面,不输入密码就不登录,oMLX、magpie、fleet-ops 等 LaunchAgent 全部不起来;`pmset autorestart=1` 过不了这一关。Studio 是常驻推理节点,可用性优先。

## 操作(需要用户本人,涉及管理员密码,我无法代办)
1. 在 Studio 的 Claude Code 里输入(`!` 前缀会在本会话里执行并回显):
   ```
   ! sudo fdesetup disable
   ```
   输入管理员密码。解密在后台进行,期间机器可正常使用;`fdesetup status` 显示 `FileVault is Off.` 即完成。
2. 解密完成后开启自动登录:系统设置 → 用户与群组 → "自动登录" 选 `xiamingxing`(FileVault 关闭后该选项才可选)。
3. 重启一次验证:`launchctl list | grep -E "omlx|magpie|fleetops"`;`curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/v1/models`(200);SwiftBar 菜单栏恢复。

## 关闭后的代价与补偿
- 磁盘不再整盘加密:有人**拿到机器本体并开机**就能进入桌面(自动登录)。Apple 芯片的内置 SSD 仍有硬件级加密,防的是"拆盘读取";防不了"开机直接用"。建议把 Studio 放在可控的物理环境。
- 自动登录会让登录钥匙串随登录解锁,这正是服务重启后还能读钥匙串里网关密钥(`fleet-ops/magpie-gateway`)的前提;反过来也意味着物理接触 = 能读钥匙串。
- 建议:屏幕保护/显示器睡眠后要求密码(系统设置 → 锁定屏幕),远程仍靠 SSH 密钥。

## 仍可选
- 小 UPS:断电变有序关机。
- 若以后想恢复加密,再开 FileVault 并改用 `sudo fdesetup authrestart` 做计划内重启。
