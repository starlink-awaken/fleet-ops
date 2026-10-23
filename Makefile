.PHONY: test gen check lint install-swiftbar

test:
	uv run --python 3.12 python -m unittest discover -s tests -v

gen:
	uv run --script tools/inventory_gen.py --write

check:
	uv run --script tools/inventory_gen.py --check

lint:
	shellcheck tools/watchdog.sh

# 把 SwiftBar 插件软链到插件目录(幂等)
install-swiftbar:
	ln -sfn "$(CURDIR)/swiftbar/fleet.1m.py" "$(HOME)/.config/swiftbar-plugins/fleet.1m.py"
	@echo "已安装。SwiftBar → Refresh All"
