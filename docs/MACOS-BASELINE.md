# macOS 软件基线(三台 Mac)

目标:三台 Mac(mini=hub、Studio=T1 推理、MBP=笔记本)有**同一套通用命令行工具**,各机专属的东西各管各的。
清单以 `macos/` 为准,不靠记忆。

## 文件

| 文件 | 作用 |
| --- | --- |
| `macos/Brewfile.common` | 三台都该有的通用 CLI(现代 CLI、git 工作流、脚本质量、运维) |
| `macos/Brewfile.studio` | Studio 专属增量(bun、starship、macmon/btop、colima 容器栈);保持精简,内存磁盘留给模型 |
| `macos/tmux.conf` | tmux 基线(Claude Code 透传、true color、50000 行历史、沿目录分屏) |

## 用法

```sh
make brew-check                                   # 只读:列出不满足基线的项
brew bundle --file=macos/Brewfile.common          # 应用通用基线
brew bundle --file=macos/Brewfile.studio          # 仅 Studio
```

注意 `brew bundle check` 会把**过期**也报成"需要安装或更新",不等于缺失;判断缺失用 `brew list --formula <名>`。

## 有意不同步的东西

- **AI 代理/CLI 与 uv/npm 全局工具**:mini 与 MBP 各装了上百个,差异大且多为实验品,Studio 不照搬。
- **Claude Code skills**:mini 289 个、MBP 245 个、Studio 1 个——需要哪些由用户挑,不批量复制。
- **密钥、SSH 私钥、magpie 域、macOS defaults、放宽安全的 git/Claude 设置**(红线,见 SECURITY.md)。
- **dotfiles 仓库**:mini/MBP 的 zsh/git 来自各自 `dotfiles/dot/hosts/<主机>/` 的软链;mini 的仓有他人在途改动,不替他人提交。Studio 用独立的个人层 `~/.zsh/conf.d/`。

## 2026-10-25 执行记录

- Studio 新装:yq shfmt just hyperfine watchexec tig dua-cli git-filter-repo trufflehog ruff macmon rclone go;升级 gh、git-lfs。
- mini 补装:yq direnv git-delta git-lfs just shfmt hyperfine watchexec trufflehog(`HOMEBREW_NO_INSTALL_UPGRADE=1`,不升级既有依赖;`bash` 作为依赖被带入)。
- MBP 补装:yq git-lfs just shellcheck shfmt hyperfine watchexec rclone。
- 发现:mini 与 MBP 的 `.gitconfig` 都设了 `filter.lfs.required = true`,但此前两台**没有装 git-lfs**,LFS 仓库会直接报错;现已补装。
- Studio SSH:`Include` fleet 生成的别名片段,对 mini/mbp 开连接复用(`ControlPersist 10m`)。⚠⚠⚥ **Include 放置规则(2026-11-07 21:4x 三机逐一核过)**:`Include` 必须落在**顶层**(所有 `Host` 块之前)⇒ **两种合法形态**:① 直接放在文件最前面(mini 就是第 2 行);② 放在一个 `Match all` 块里、且该 `Match all` 在所有 `Host` 块之前(Studio 是第 33–34 行)。⇒ ⇒ **非法形态:落在某个具体 `Host <名字>` 块内部** ⇒ 那时 Include 变成**条件包含** ⇒ 它自己的 `Host` 段**完全不生效**(受控实验:`zzz-a` 在块内 → 不解析;放顶层 → 1.1.1.1)。
- ⚠⚠⚥ **2026-11-07 21:4x 在 MBP 上踩到同一个坑(已修)**: MBP 的 `~/.ssh/config` 把 `Include ~/Project/fleet-ops/generated/ssh_config.fleet` 放在**第 52 行、且落在 `Host tencent-sv` 块内部**(没有终止的 Host 行)⇒ ⇒ **整份生成配置在 MBP 上一直是哑的**(ssh 实测: Include 在 Host 块内部时,它自己的 Host 段**完全不生效**; 放在顶层才生效 ⇒ 受控实验: `zzz-a` 在块内 → 不解析, 在顶层 → 1.1.1.1)⇒ ⇒ 表现为「`ssh -G` 解析不出 fleet 独有别名(ai-infer-01 / mac-studio / mbp-master …)」。
  ⇒ **修法**: Include 移到文件**最前面**(第一个 Host 块之前)—— mini 本来就在第 2 行 ⇒ **两机语义一致(生成优先 ⇒ 走 tailnet 地址)**。
  ⇒ ⚠ **代价要知道**: 生成优先意味着同名别名的**地址**由清单决定(如 `embp2014` 从手写的旧家网段 192.168.31.195 改成 tailnet 100.65.44.118 —— 这是改进); 但**同名别名的手写参数**(User/Port/ProxyJump/StrictHostKeyChecking)**会被生成段盖掉** ⇒ 需要特殊参数就别在清单里登记同名。
  ⇒ ⚠ **诊断口诀**: `ssh -v -G <别名> | grep 'Reading configuration data'` 看有没有读到生成文件; **读到 ≠ 生效** ⇒ 再看 `ssh -G <别名> | grep hostname` 是不是还是别名本身(是 ⇒ 段没生效)。
- Studio 新增 `~/.tmux.conf` 与 `~/.local/bin/tailscale`(包装脚本;软链会因 bundleIdentifier 未知而崩)。
- ⚠⚠⚥ **2026-11-07 21:5x:MBP 的 git 到 github 不通 ⇒ 改走「从 mini 取 git 对象」**(实测):`git fetch` **rc=124 超时**(git/https 协议层挂住)⇒ 但 `curl https://github.com/` 首页 **能通(200)** ⇒ ⇒ **不是网络不通,是 git 协议这条路径不通**。
  ⇒ **根因**:MBP 的 git 全局配置里 `http.https://github.com.proxy=127.0.0.1:7890` 指向一个**当时已经死了的代理** ⇒ ⇒ 走代理 → 连接被拒/挂死(000);清掉后直连 → 200。⇒ **处置**: `git config --global --unset http.https://github.com.proxy`(已清,之后若代理真活着再按需加回)。
  ⇒ **替代同步路径(实测可行,不经 github)**:MBP 直接从 mini 的本地仓库取对象 ⇒

  ```sh
  # 在 MBP 上(以 fleet-ops 为例)
  cd ~/Project/fleet-ops
  git fetch ssh://mini/Users/xiamingxing/Project/fleet-ops main
  git merge --ff-only FETCH_HEAD
  ```

  ⇒ ⚠ **前提**:MBP 必须能用 **`ssh mbp` 反向回连 mini** ⇒ 也就是 **MBP 的 `~/.ssh/config` 里 `mini`/`mini-ts` 别名要正常** ⇒ ⇒ **正好依赖上面那条 Include 修复**(Include 哑的时候 `ssh mini` 走的是手写 Host 块 ⇒ 可能连的是旧地址)⇒ ⇒ **两条坑叠在一起,修完 Include 这条才走得通**。
  ⇒ ⚠ **push 方向(2026-11-08 实测订正)**:mini ⇒ github 正常;**MBP ⇒ GitHub 网络已恢复**(`git ls-remote origin main` **rc=0 成功**,`curl https://github.com/` 200)⇒ ⇒ **但 `gh` 没装 ⇒ git credential helper 报 `gh: command not found`** ⇒ ⇒ **需要认证的 push 仍不可用**;无认证的 fetch/ls-remote 可用 ⇒ ⇒ **仍建议**:要发布 MBP 上的改动,先在 MBP 提交 → mini 取对象合并 → 由 mini 推 origin(本轮 dotfiles 收敛就是这么做的:`c70e917` ⇒ `b34f7aa` ⇒ 两机同提交)。

## 待办

- 👤 主机名:Studio 的 `scutil --get HostName` 未设置,终端/日志里显示 `bogon`(反向解析给的)。需 sudo:`! sudo scutil --set HostName studio-01`
- 👤 Time Machine 无目标;Studio 只有 mini 每天拉取的配置归档,没有整机备份
- `brew outdated --formula`(2026-11-08 在 **mini** 实测)还剩:`fd` / `fmt` / `fzf` / `langgraph-cli` / `pipx` / `summarize`;GUI 应用(claude、cursor、chrome…)不在运行中升级。更正:colima 实际没在运行,docker/docker-compose 已于 10-25 升级(29.9.2 / 5.6.1)

## skills / MCP(2026-10-25)

**结构**:skills 内容源是 iCloud `SharedConf/Skills-Common`(三台共用,由 iCloud 同步内容);magpie Library 只负责登记并把它们链接进各 agent。mini/MBP 的 WebDAV 同步包含 library,Studio 的不含。magpie 的 library 同步只能整体开关、不能按 skill 挑,且 mini/MBP 之间会互相覆盖;真实使用的 skill 只有十来个。

**Studio 的做法(用户 2026-10-25 确认,精选子集)**:不开 library 同步,不碰 magpie 配置。
- `config/skills-core.txt` 列 14 个核心 skill;`make skills-sync`(`tools/sync_skills.sh`)把它们从 iCloud 源软链到 `~/.claude/skills`。幂等;只管理指向来源目录的软链,遇同名实体/别处软链跳过并报告;`--prune` 才会删已移出清单的链接;不碰 `~/.claude/skills/synced`(账号同步的官方 skills)。增删 skill 只改清单。
- MCP:`claude mcp add --scope user --transport http` 加了 deepwiki、exa;context7 已由账号的 claude.ai 连接器提供,不重复加。
- Studio magpie library 里 10-20 遗留的 121 个目录(31MB,未链到任何 agent)属 magpie 数据,未清理。

**为什么不直接开 library 同步**:会把约 430 个 skills、约 60 个 MCP(其中 14 个写死 mini 本地路径,Studio 上不存在;38 个分配给 Claude)写进 Studio 的 Claude Code,拖慢启动、占用上下文。

## Studio 语言服务器

pyright、typescript-language-server、bash-language-server、yaml-language-server 已装(`Brewfile.studio`)。用 brew 而不是 `npm -g`,避免弄脏 work-agent 托管的 Node 目录;brew 会连带装 node/openssl@4,但 PATH 里仍是 work-agent 的 node 24(已验证)。
