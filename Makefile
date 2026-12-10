.PHONY: test gen check lint install-swiftbar brew-check skills-sync sync-iterm2 drift

test:
	# 依赖从 requirements-dev.txt 取（仓内唯一声明处）：仓内已有 pytest 风格的测试
	# (如 tests/test_federated_config_projection.py、tests/test_world_observatory_agy.py)，
	# unittest discover 收集时会 import 它们，缺 pytest / yaml 会导致 loader 报 ImportError。
	uv run --with-requirements requirements-dev.txt --python 3.12 python -m unittest discover -s tests -v

gen:
	uv run --script tools/inventory_gen.py --write

check:
	uv run --script tools/inventory_gen.py --check

drift:
	uv run --script tools/drift_check.py

sync-iterm2:
	@DP="$(HOME)/Library/Application Support/iTerm2/DynamicProfiles"; \
	TMP="$(HOME)/Library/Application Support/iTerm2/.ssh-fleet.json.tmp"; \
	if [ -d "$$DP" ] && [ -f "$(HOME)/dotfiles/bin/iterm2-fleet-profiles.ts" ]; then \
		if [ -f "$$DP/ssh-fleet.json" ]; then \
			bun "$(HOME)/dotfiles/bin/iterm2-fleet-profiles.ts" --inventory "$(CURDIR)/generated/iterm2-fleet.json" --existing "$$DP/ssh-fleet.json" --out "$$TMP"; \
		else \
			bun "$(HOME)/dotfiles/bin/iterm2-fleet-profiles.ts" --inventory "$(CURDIR)/generated/iterm2-fleet.json" --out "$$TMP"; \
		fi; \
		/bin/mv -f "$$TMP" "$$DP/ssh-fleet.json"; \
		bun "$(HOME)/dotfiles/bin/iterm2-fleet-profiles.ts" --inventory "$(CURDIR)/generated/iterm2-fleet.json" --check "$$DP/ssh-fleet.json"; \
	else \
		echo "跳过 iTerm2 同步（未检测到 DynamicProfiles 或 ~/dotfiles/bin/iterm2-fleet-profiles.ts）"; \
	fi

lint:
	shellcheck tools/watchdog.sh tools/sync_skills.sh

# 把 SwiftBar 插件软链到插件目录(幂等)
install-swiftbar:
	ln -sfn "$(CURDIR)/swiftbar/fleet.1m.py" "$(HOME)/.config/swiftbar-plugins/fleet.1m.py"
	@echo "已安装。SwiftBar → Refresh All"

# 校验本机是否满足 macOS 软件基线(只读;缺什么会列出来)
brew-check:
	brew bundle check --file=macos/Brewfile.common --verbose

# 按 config/skills-core.txt 把 git 真源里的 skill 软链到 ~/.claude/skills(幂等,不覆盖已有)
skills-sync:
	tools/sync_skills.sh
