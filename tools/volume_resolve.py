#!/usr/bin/env python3
"""volume_resolve.py —— **外置卷角色的唯一解析口**（2026-11-10 · 卷角色收敛 第 1 步）

⚠⚠⚥⚠▣ **⚠ 为什么要有这个**（⚠ 2026-11-10 实测）——
⚠ **舰队此前靠【卷名】互相指认，而名字已经不是身份了**：
⚠  - ⚠ `/Volumes/Model`：mini 是 1.0 TB USB SSD（UUID `9AD4869E…`）· MBP 是 2 TB PCIe（⚠ 同名不同物）
⚠  - ⚠ 2026-11-10：`/Volumes/Lex` **原地改名为** `/Volumes/Data` ⇒ ⇒ **改卷名 = 改路径 = 断软链**
⚠ ⇒ ⇒ **各机脚本必须【按角色解析】**，不许再写死 `/Volumes/<卷名>/...`。

⚠⚠⚥ **⚠ 本模块【不持有任何卷名字面量】** ——
⚠ 卷角色事实的真源 = fleet-ops `inventory/hosts.toml` 的 `[[volume]]` 段
⚠ ⇒ 投影 `generated/volumes.json`（⚠ 由 `tools/inventory_gen.py` 生成 ⇒ CI 保证与真源同步）
⚠ ⇒ ⇒ **解析口径 = 角色（models / weights / store / aux）⇒ 挂载点**。

⚠⚠⚥ **⚠ 三条解析路径，优先级固定（⚠ 都是【真源的投影】，⚠ 不是抄写）** ——
⚠ ① `inventory/hosts.toml`（⚠ 真源 · ⚠ 本机 python ≥ 3.11 有 tomllib 时直接读它）
⚠ ② `generated/volumes.json`（⚠ 投影 · ⚠ ① 读不到时的兜底）
⚠ ⇒ ⇒ **两条都读不到 ⇒ 退出码 2「不可判」**（⚠ **读不到 ≠ 没有** ⇒ ⇒ **绝不猜、绝不回落硬编码**）

⚠⚠⚥⚠▣ **⚠ 三种结局，三个退出码（⚠ 别把它们折成一个）** ——
| 退出码 | ⚠ 含义 | ⚠ 判据 |
|---|---|---|
| ⚠ **0** | ⚠ **解析到了** | ⚠ 台账有该角色 ＋ 挂载点此刻在 |
| ⚠ **2** | ⚠ **不可判** | ⚠ 台账读不到 / 本机不在册 / 该角色未登记（⚠ **不是「没有这块盘」**） |
| ⚠ **3** | ⚠ **在册但此刻不可用** | ⚠ 台账有它，但**挂载点此刻不在**（⚠ 盘没插/没挂）**或**挂载点上**是另一块盘**（⚠ UUID 对不上） |

⚠⚠⚥ **⚠ 两种用法（⚠ 同一份逻辑，⚠ 两种出口）** ——
⚠ ① **当命令用**（⚠ shell 脚本）：`fleet-volume models` ⇒ 打印挂载点
⚠ ② **当库用**（⚠ Python 脚本）：`import volume_resolve` ⇒
⚠    `volume_resolve.resolve('models')` ⇒ **返回 (挂载点, 错误说明)**
⚠    （⚠ **返回 None ⇒ 不可判 ⇒ 调用方不许自己兜一个路径**）

用法：
    volume_resolve.py models                 # 打印本机 models 角色的挂载点
    volume_resolve.py --field uuid weights    # 打印该角色的 UUID
    volume_resolve.py --json models           # 机器读（一个 JSON 对象）
    volume_resolve.py --list                  # 列本机登记的全部角色
    volume_resolve.py --all                   # 列全舰队（⚠ 不限本机）

退出码：0 = 解析到了 · 2 = 不可判 · 3 = 在册但此刻不可用（⚠ stderr 会写明原因）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from fleetlib import local_host_id as _local_host_id
except ImportError:  # pragma: no cover - ⚠ 只在脱离仓内路径时才会发生
    def _local_host_id() -> str | None:
        env = os.environ.get('FLEET_OPS_HOST')
        if env:
            return env.strip()
        try:
            return (Path(os.environ.get(
                'FLEET_OPS_CONFIG',
                Path.home() / '.config' / 'fleet-ops')) / 'host').read_text().strip() or None
        except OSError:
            return None


#: ⚠ **fleet-ops 仓的候选位置**（⚠ 显式参数 → 环境变量 → 约定路径）
FLEET_OPS_CANDIDATES = (
    '~/Project/fleet-ops',
    '~/dotfiles/../fleet-ops',
)

#: ⚠ **diskutil 的超时**（⚠ 有界 ⇒ 挂住也不拖死调用方 —— ⚠ §5.79 记过外置盘会 open() 挂死）
DISKUTIL_TIMEOUT = 15

EXIT_OK = 0
EXIT_UNJUDGEABLE = 2
EXIT_UNAVAILABLE = 3


def fleet_ops_dir(explicit: str | None = None) -> Path | None:
    """⚠ **找 fleet-ops 仓**（⚠ 读不到就返回 None ⇒ ⇒ **不可判**，⚠ 不猜）。

    ⚠⚠⚥ **⚠ 显式指定就是【排他】的** —— ⚠ 给了 `--fleet-ops-dir` / `FLEET_OPS_DIR`
    ⚠ 却没找到 ⇒ ⇒ **不静默回落**到约定路径（⚠ 回落 = 悄悄读��了另一份台账）。
    """
    if explicit:
        path = Path(os.path.expanduser(explicit)).resolve()
        return path if (path / 'inventory' / 'hosts.toml').is_file() else None
    env = os.environ.get('FLEET_OPS_DIR')
    if env:
        path = Path(os.path.expanduser(env)).resolve()
        return path if (path / 'inventory' / 'hosts.toml').is_file() else None
    for raw in FLEET_OPS_CANDIDATES:
        path = Path(os.path.expanduser(raw)).resolve()
        if (path / 'inventory' / 'hosts.toml').is_file():
            return path
    return None


def _read_toml_volumes(base: Path) -> list[dict]:
    """⚠ 从真源 `inventory/hosts.toml` 读 `[[volume]]`（⚠ 读不到 ⇒ ⇒ 返回 []）。"""
    try:
        import tomllib
    except ImportError:
        return []
    try:
        with open(base / 'inventory' / 'hosts.toml', 'rb') as fh:
            return list(tomllib.load(fh).get('volume', []) or [])
    except (OSError, ValueError):
        return []


def _read_projection_volumes(base: Path) -> list[dict]:
    """⚠ 从投影 `generated/volumes.json` 读（⚠ 真源读不到时的兜底）。"""
    try:
        with open(base / 'generated' / 'volumes.json', 'r', encoding='utf-8') as fh:
            return list(json.load(fh).get('volumes', []) or [])
    except (OSError, ValueError):
        return []


def load_volumes(fleet_dir: Path | None = None) -> tuple[list[dict], str]:
    """⚠ **读卷台账** ⇒ 返回 (卷列表, 来源说明)。⚠ 两条路都读不到 ⇒ ⇒ ([], '不可判')。"""
    base = fleet_ops_dir(fleet_dir)
    if base is None:
        return [], '找不到 fleet-ops 仓（⚠ 不可判）'
    vols = _read_toml_volumes(base)
    if vols:
        return vols, str(base / 'inventory' / 'hosts.toml')
    vols = _read_projection_volumes(base)
    if vols:
        return vols, str(base / 'generated' / 'volumes.json')
    return [], '读不到卷台账（⚠ 真源与投影都读不到 ⇒ 不可判）'


def local_host_id() -> str | None:
    """⚠ **本机在台账里的 id**（⚠ 读不到 ⇒ None ⇒ ⇒ **不可判**）。"""
    return _local_host_id()


def _diskutil_uuid(mount: str) -> tuple[str | None, str]:
    """⚠ **只读**取挂载点上的卷 UUID ⇒ 返回 (uuid, 错误说明)。

    ⚠⚠⚥ **⚠ 读不到 ≠ 坏了** —— `diskutil` 跑不起来/超时 ⇒ ⇒ 返回 (None, 说明)
    ⚠ ⇒ ⇒ **调用方不许把「读不到」折成「UUID 不符」**（⚠ 那会误判成挂错盘）。
    """
    try:
        proc = subprocess.run(['diskutil', 'info', '-plist', mount],
                              capture_output=True, timeout=DISKUTIL_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, 'diskutil 超时（⚠ 不可判）'
    except (OSError, ValueError) as exc:
        return None, 'diskutil 跑不起来：%s（⚠ 不可判）' % type(exc).__name__
    if proc.returncode != 0 or not proc.stdout:
        return None, 'diskutil 读不到 %s（⚠ 不可判）' % mount
    try:
        import plistlib
        info = plistlib.loads(proc.stdout)
    except Exception:                      # ⚠ 解析失败也是「读不到」
        return None, 'diskutil 输出解析不了（⚠ 不可判）'
    uuid = str(info.get('VolumeUUID') or '').upper()
    if not uuid:
        return None, 'diskutil 没给 VolumeUUID（⚠ 不可判）'
    return uuid, ''


def resolve(role: str, fleet_dir: Path | None = None, host_id: str | None = None,
            verify: bool = True) -> tuple[str | None, str, dict]:
    """⚠ **按角色解析本机的挂载点** ⇒ 返回 (挂载点, 错误说明, 明细)。

    ⚠⚠⚥ **⚠ 三种结局**（⚠ 绝不折成一个）：
    ⚠  - ⚠ (路径, '', 明细) ⇒ **解析到了**
    ⚠  - ⚠ (None, 原因, 明细) ⇒ **不可判**（⚠ 台账读不到 / 本机不在册 / 角色未登记）
    ⚠  - ⚠ (None, 原因, 明细) + 明细['unavailable']=True ⇒ **在册但此刻不可用**
    """
    vols, source = load_volumes(fleet_dir)
    detail: dict = {'role': role, 'source': source, 'unavailable': False}
    if not vols:
        return None, source, detail

    hid = host_id if host_id is not None else local_host_id()
    detail['host'] = hid or ''
    if not hid:
        return None, '读不到本机在台账里的 id（⚠ 不可判）', detail

    mine = [v for v in vols if v.get('host') == hid]
    detail['host_volumes'] = len(mine)
    hits = [v for v in mine if v.get('role') == role]
    if not hits:
        return None, ('本机（%s）台账里没有角色 %r（⚠ 未登记 ≠ 没有这块盘 ⇒ 不可判）'
                      % (hid, role)), detail
    if len(hits) > 1:
        return None, ('本机（%s）的角色 %r 登记了 %d 条（⚠ 台账自相矛盾 ⇒ 不可判）'
                      % (hid, role, len(hits))), detail

    vol = hits[0]
    mount = str(vol.get('mount') or '')
    uuid = str(vol.get('uuid') or '').upper()
    detail.update({
        'volume_id': vol.get('id'),
        'mount': mount,
        'uuid': uuid,
        'purpose': vol.get('purpose', ''),
        'state': vol.get('state', ''),
    })
    if not mount:
        return None, '台账里 %s 没有 mount（⚠ 不可判）' % vol.get('id'), detail

    if not os.path.isdir(mount):
        detail['unavailable'] = True
        return None, ('%s 登记在 %s，但挂载点此刻不在（⚠ 盘没插/没挂 ⇒ 在册但不可用）'
                      % (role, mount)), detail

    if verify and uuid:
        measured, err = _diskutil_uuid(mount)
        detail['measured_uuid'] = measured or ''
        if measured and measured != uuid:
            detail['unavailable'] = True
            return None, ('%s 的挂载点 %s 上是另一块盘（实测 UUID %s ≠ 台账 %s）'
                          % (role, mount, measured, uuid)), detail
        if not measured:
            detail['uuid_verified'] = False
            detail['uuid_note'] = err

    detail['uuid_verified'] = bool(detail.get('measured_uuid'))
    return mount, '', detail


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='外置卷角色的唯一解析口（不持有任何卷名字面量）')
    parser.add_argument('role', nargs='?', help='角色名（如 models / weights）')
    parser.add_argument('--field', default='mount',
                        choices=('mount', 'uuid', 'host', 'volume_id'),
                        help='要解析的面')
    parser.add_argument('--json', action='store_true', help='机器读')
    parser.add_argument('--list', action='store_true', help='列本机登记的全部角色')
    parser.add_argument('--all', action='store_true', help='列全舰队（⚠ 不限本机）')
    parser.add_argument('--no-verify', action='store_true',
                        help='⚠ 不核 UUID（⚠ 快一点，⚠ 但拿不到「挂错盘」那道闸）')
    parser.add_argument('--fleet-ops-dir', default=None)
    args = parser.parse_args(argv)

    if args.list or args.all:
        vols, source = load_volumes(args.fleet_ops_dir)
        if not vols:
            print(source, file=sys.stderr)
            return EXIT_UNJUDGEABLE
        if not args.all:
            hid = local_host_id()
            if not hid:
                print('读不到本机在台账里的 id（⚠ 不可判）', file=sys.stderr)
                return EXIT_UNJUDGEABLE
            vols = [v for v in vols if v.get('host') == hid]
        if args.json:
            print(json.dumps({'source': source, 'volumes': vols},
                             ensure_ascii=False, indent=2, sort_keys=True))
        else:
            for v in vols:
                print('%s\t%s\t%s\t%s' % (v.get('host'), v.get('role'),
                                         v.get('uuid', ''), v.get('mount', '')))
        return EXIT_OK

    if not args.role:
        parser.error('要给一个角色名（或用 --list）')

    mount, err, detail = resolve(args.role, args.fleet_ops_dir,
                                  verify=not args.no_verify)
    if args.json:
        payload = dict(detail)
        payload['mount'] = mount or ''
        payload['error'] = err
        payload['state'] = 'resolved' if mount else (
            'unavailable' if detail.get('unavailable') else 'unjudgeable')
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    elif mount:
        if args.field == 'mount':
            print(mount)
        elif args.field == 'uuid':
            print(detail.get('uuid', ''))
        elif args.field == 'host':
            print(detail.get('host', ''))
        else:
            print(detail.get('volume_id', ''))
    else:
        print(err, file=sys.stderr)

    if mount:
        return EXIT_OK
    return EXIT_UNAVAILABLE if detail.get('unavailable') else EXIT_UNJUDGEABLE


if __name__ == '__main__':
    raise SystemExit(main())
