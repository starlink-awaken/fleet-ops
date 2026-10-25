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
- Studio SSH:`Include` fleet 生成的别名片段(须置于 `Match all` 之后,否则 `Include` 落进上一个 Host 块变成条件包含),对 mini/mbp 开连接复用(`ControlPersist 10m`)。
- Studio 新增 `~/.tmux.conf` 与 `~/.local/bin/tailscale`(包装脚本;软链会因 bundleIdentifier 未知而崩)。

## 待办

- 👤 主机名:Studio 的 `scutil --get HostName` 未设置,终端/日志里显示 `bogon`(反向解析给的)。需 sudo:`! sudo scutil --set HostName studio-01`
- 👤 Time Machine 无目标;Studio 只有 mini 每天拉取的配置归档,没有整机备份
- `brew outdated` 里 docker/docker-compose/bun/python@3.15/openssl@4 等未升(colima 容器在用,升级需选窗口);GUI 应用(claude、cursor、chrome…)不在运行中升级
