# ⚠ 解释器探测（2026-12-14）：中枢机器**没有 uv**，原先所有 `uv run` 都失败。
#   优先级：uv（若装了）> /opt/homebrew/bin/python3.13 > python3。
#   `test` 那条需要 pytest/pyyaml，只有 uv 能自动装 ⇒ 无 uv 时明确报错而非静默失败。
UV := $(shell command -v uv 2>/dev/null)
PY313 := /opt/homebrew/bin/python3.13
RUN := $(if $(UV),$(UV) run --script, $(if $(wildcard $(PY313)),$(PY313) -B, python3 -B))

.PHONY: test test-pytest gen check lint install-swiftbar brew-check skills-sync sync-iterm2 drift norm

# `test` 与 .github/workflows/ci.yml 的 unittest 主体、HawkUI API unittest 和 projection pytest 命令一致；改一处必须同步另一处。
# 依赖只从 requirements-dev.txt（仓内唯一声明处）取，不在此另写版本清单。
# unittest 主体与 HawkUI API 走独立 unittest discover；UI、freshness 与 pure projections/contracts 用 pytest 入口。
# discover -t .：以包模式导入 tests.test_*，tests/__init__.py → conftest.py 全局子进程守卫才会生效
#   （无 -t 时模块以裸 test_* 导入，tests 包不加载，守卫形同虚设——实测堆栈不经 conftest）。
test: norm
	@if [ -z "$(UV)" ]; then \
	  echo '[SKIP] make test 需要 uv（自动装 requirements-dev.txt 依赖）；本机无 uv。' >&2; \
	  exit 2; \
	fi
	uv run --with-requirements requirements-dev.txt --python 3.12 python -m unittest discover -s tests -t . -v
	uv run --with-requirements requirements-dev.txt --python 3.12 python -m unittest tests/test_fleet_service_probe.py -v
	cd hawkui && PYTHONPATH=.. uv run --project . --with-requirements ../requirements-dev.txt --python 3.12 python -m unittest discover -s tests -v
	cd hawkui && PYTHONPATH=.. uv run --project . --with-requirements ../requirements-dev.txt --python 3.12 python -m pytest ../tests/test_hawkui_ui_contract.py ../tests/test_observation_timestamps.py ../tests/test_product_entries.py ../tests/test_world_observatory_agy.py ../tests/test_federated_config_projection.py -v
	node --test tests/test_hawkui_discovery_freshness.mjs tests/test_hawkui_service_health.mjs tests/hawkui_naming.test.cjs tests/test_hawkui_observation_summary.mjs

# 单独运行 HawkUI UI / observation / projection contract 测试。
test-pytest:
	@if [ -z "$(UV)" ]; then \
	  echo '[SKIP] make test-pytest 需要 uv；本机无 uv。' >&2; \
	  exit 2; \
	fi
	cd hawkui && PYTHONPATH=.. uv run --project . --with-requirements ../requirements-dev.txt --python 3.12 python -m pytest ../tests/test_hawkui_ui_contract.py ../tests/test_observation_timestamps.py ../tests/test_product_entries.py ../tests/test_world_observatory_agy.py ../tests/test_federated_config_projection.py -v

gen:
	$(RUN) tools/inventory_gen.py --write

check:
	$(RUN) tools/inventory_gen.py --check

drift:
	$(RUN) tools/drift_check.py

# 服务运维规范校验（harness/SERVICE-OPS.md 的可机器判定部分）。
# 新增/修改服务登记后必须先跑这个再提交；违规会以非零码退出。
norm:
	$(RUN) tools/norm_check.py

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
