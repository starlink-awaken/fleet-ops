"""tests パッケージ初期化：全テストに子プロセス守衛を適用。

conftest.py で subprocess.run をガード付き関数にすり替え、
整套単テストのどの subprocess.run 呼び出しも
fork+exec デッドキルから保護される。
"""
from . import conftest  # noqa: F401
