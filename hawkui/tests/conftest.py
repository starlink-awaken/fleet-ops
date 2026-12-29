import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


@pytest.fixture(autouse=True)
def isolate_hawkui_paths(tmp_path, monkeypatch):
    from hawkui import server

    config_path = tmp_path / "config.json"
    state_path = tmp_path / "state"
    state_path.mkdir()
    monkeypatch.setattr(server, "CONFIG_PATH", config_path)
    monkeypatch.setattr(server, "FLEET_STATE", state_path)
    monkeypatch.setattr(server._pf, "system", lambda: "Linux")
    yield
