.PHONY: test gen check lint install-swiftbar brew-check skills-sync

test:
	uv run --python 3.12 python -m unittest discover -s tests -v

gen:
	uv run --script tools/inventory_gen.py --write

check:
	uv run --script tools/inventory_gen.py --check

lint:
	shellcheck tools/watchdog.sh tools/sync_skills.sh

# 把 SwiftBar 插件软链到插件目录(幂等)
install-swiftbar:
	ln -sfn "$(CURDIR)/swiftbar/fleet.1m.py" "$(HOME)/.config/swiftbar-plugins/fleet.1m.py"
	@echo "已安装。SwiftBar → Refresh All"

# 校验本机是否满足 macOS 软件基线(只读;缺什么会列出来)
brew-check:
	brew bundle check --file=macos/Brewfile.common --verbose

# 按 config/skills-core.txt 把 iCloud 来源里的 skill 软链到 ~/.claude/skills(幂等,不覆盖已有)
skills-sync:
	tools/sync_skills.sh
