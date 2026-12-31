"""无 I/O 的观测投影。UTC epoch 秒；文件更新时间不代表主机样本时间。

兼容 Python 3.9，供 HawkUI 与 SwiftBar 共用；不导入 server 或读取配置。
"""
from __future__ import annotations

import math


def valid_epoch(value, now):
    # Python 整数有限，超大 JSON 整数不能先转成浮点数。
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 < value <= now and (isinstance(value, int) or math.isfinite(value)))


STALE_AFTER_S = 15 * 60  # 与 fleet-ops 采集周期对齐: 超过 15 分钟视为过期(HawkUI 与 SwiftBar 共用)


def state_age(state, now):
    """state.json 顶层 ts → 距今秒数;非法/缺失返回 None。"""
    ts = state.get("ts") if isinstance(state, dict) else None
    return now - ts if valid_epoch(ts, now) else None


def is_stale(state, now, limit=STALE_AFTER_S):
    """采集快照是否过期(时间戳非法或距上次采集超过 limit 秒)。"""
    age = state_age(state, now)
    return age is None or age > limit


def host_status(host):
    result = host.get('observation_result')
    if result == 'timeout':
        return 'timeout'
    if result == 'relay_unreachable':
        # ⚠⚠⚥ 节点**在线**但 SSH 数据面不通(台账 §0.73)⇒ ⇒ 单独一种状态
        #   ⇒ ⇒ 不许混进「不可达」⇒ ⇒ 混进去就是喊「机器挂了」⇒ ⇒ 运维会去查电、查机器
        return 'relay_unreachable'
    state = host.get('state')
    if state != 'up':
        return state if state in ('down', 'noaccess', 'skipped') else 'unknown'
    breaches = host.get('breaches') or {}
    for level in ('crit', 'warn'):
        if level in breaches.values():
            return level
    return 'up'


def host_observed_at(hid, host, state, now):
    """旧记录只有本轮确实采过时才能借用快照时间。null 表示时间未知。"""
    if not host:
        return None
    snapshot_ts = state.get('ts')
    if 'observed_at' in host:
        observed = host['observed_at']
        latest = snapshot_ts if valid_epoch(snapshot_ts, now) else now
        return observed if valid_epoch(observed, latest) else None
    scope = state.get('collection_scope')
    selected = state.get('selected_host_ids')
    sampled = (scope in (None, 'full') or
               (scope == 'partial' and isinstance(selected, list) and hid in selected))
    return snapshot_ts if sampled and valid_epoch(snapshot_ts, now) else None


def project_host(hid, host, state, now):
    observed = host_observed_at(hid, host, state, now)
    known = observed is not None
    source = host.get('observation_source')
    if not isinstance(source, dict):
        collector = state.get('collector') if isinstance(state, dict) and isinstance(state.get('collector'), str) and state.get('collector') else None
        source = {'collector': collector, 'transport': 'unknown'}
    selected = state.get('selected_host_ids')
    carried = (state.get('collection_scope') == 'partial'
               and isinstance(selected, list) and hid not in selected)
    return {
        **host,
        'status': host_status(host),
        'observed_at': observed if known else None,
        'attempted_at': host.get('attempted_at') if valid_epoch(host.get('attempted_at'), now) else None,
        'observation_age_s': round(now - observed, 1) if known else None,
        'observation_time_status': 'known' if known else 'unknown',
        'attempt_age_s': round(now - host['attempted_at'], 1) if valid_epoch(host.get('attempted_at'), now) else None,
        'carried_forward': carried,
        # 老采集器不写 observation_result: up 即成功样本, 其他状态如实透传
        'observation_result': ('success' if host.get('state') == 'up'
                               and host.get('observation_result') is None
                               else host.get('observation_result', 'unknown')),
        'observation_source': source,
    }


def compare(value, op, limit):
    """按 op 比较一个值与阈值 → 是否越线。

    op 语义与 hawkui/thresholds.py flatten() 一致（默认口径 ">="，与采集器
    tools/collect.py 的 breaches() 同口径）。支持 '>' / '>=' / '<' / '<='；
    未知 op 一律判 False（不产生告警，也不猜口径）。
    值不是数字（None / 文本 / 布尔）⇒ 判 False：缺样本不等于越线。
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    if op == '>':
        return value > limit
    if op == '>=':
        return value >= limit
    if op == '<':
        return value < limit
    if op == '<=':
        return value <= limit
    return False


def threshold_alerts(hosts, history, thresholds, now, sample_ts=None):
    """只把可定位到成功样本的阈值展示出来；沿用样本保留原始时间。

    老采集器不写 observed_at/observation_result: 时间回退本轮 state.ts,
    result 缺失时 up 即成功样本 —— sample_ts 由调用方(server)传 state 顶层 ts。"""
    alerts = []
    for threshold in thresholds:
        metric, op, limit = threshold['metric'], threshold['op'], threshold['value']
        minutes = threshold.get('for_minutes', 0)
        for hid, host in hosts.items():
            observed = host.get('observed_at')
            if not valid_epoch(observed, now):
                observed = sample_ts if valid_epoch(sample_ts, now) else None
            result = host.get('observation_result')
            if (host.get('state') != 'up' or result not in ('success', None)
                    or not valid_epoch(observed, now)):
                continue
            value = host.get(metric)
            if not isinstance(value, (int, float)):
                continue
            over = compare(value, op, limit)
            if not over:
                continue
            if minutes > 0:
                cutoff = observed - minutes * 60
                series = [row[hid][metric] for row in history
                          if row.get('ts', 0) >= cutoff
                          and isinstance(row.get(hid), dict)
                          and isinstance(row[hid].get(metric), (int, float))
                          and compare(row[hid].get(metric), op, limit)]
                # 保留既有首轮兜底与点数口径，本次只修正时间归属。
                if series and len(series) < max(2, int(minutes / 5)):
                    continue
            alerts.append(dict(host=hid, metric=metric, value=value, op=op,
                               threshold=limit, for_minutes=minutes,
                               severity=threshold.get('severity', 'warn'), ts=observed))
    return alerts


def passive_snapshot_coverage(state, hosts, inventory, now, state_error=None):
    """Only aggregate the already-read snapshot; no second inventory or probe.

    Missing inventory and unavailable/historical snapshots are not observed zero.
    Fresh carried-forward samples are distinct from new-round success, and none
    of these counts proves business health or confers execution authority.
    """
    keys = ('declared_host_count', 'snapshot_host_count', 'declared_hosts_in_snapshot',
            'declared_missing_count', 'unexpected_snapshot_count', 'fresh_successful_observations',
            'fresh_successful_new_round', 'fresh_successful_carried_forward', 'fresh_attempt_count')
    counts = dict.fromkeys(keys)
    declared = set(inventory) if isinstance(inventory, dict) and inventory and all(isinstance(k, str) and k for k in inventory) else None
    if declared is not None:
        counts['declared_host_count'] = len(declared)
    observed_at = state.get('ts') if isinstance(state, dict) else None
    known = valid_epoch(observed_at, now)
    expiry = observed_at + STALE_AFTER_S if known else None
    result = {'schema': 'fleet.snapshot-coverage/v1', 'scope': 'PASSIVE_SNAPSHOT_COUNT_ONLY',
              'inventory_state': 'DECLARED' if declared is not None else 'UNKNOWN',
              'snapshot_state': 'UNAVAILABLE' if state_error == 'unavailable' else 'INVALID' if state_error or not known else 'STALE' if now > expiry else 'CURRENT',
              'observed_at_epoch': observed_at if known else None, 'expires_at_epoch': expiry,
              'counts_valid_until_epoch': None,
              'ttl_seconds': STALE_AFTER_S, 'coverage': counts,
              'denominator_semantics': 'declared_hosts_not_required_probe_targets',
              'business_health': 'UNKNOWN', 'execution_authority': False}
    if result['snapshot_state'] != 'CURRENT':
        return result
    if not isinstance(hosts, dict) or not hosts or any(not isinstance(k, str) or not k or not isinstance(v, dict) for k,v in hosts.items()):
        result['snapshot_state'] = 'INVALID'
        return result
    selected = set(hosts)
    counts['snapshot_host_count'] = len(selected)
    if declared is not None:
        counts['declared_hosts_in_snapshot'] = len(declared & selected)
        counts['declared_missing_count'] = len(declared - selected)
        counts['unexpected_snapshot_count'] = len(selected - declared)
    def fresh(ts):
        return valid_epoch(ts, now) and now - ts <= STALE_AFTER_S
    successes = [row for row in hosts.values() if row.get('state') == 'up' and row.get('observation_result') == 'success'
                 and row.get('observation_time_status') == 'known' and fresh(row.get('observed_at'))]
    counts['fresh_successful_observations'] = len(successes)
    counts['fresh_successful_new_round'] = sum(row.get('carried_forward') is False for row in successes)
    counts['fresh_successful_carried_forward'] = sum(row.get('carried_forward') is True for row in successes)
    attempts = [row.get('attempted_at') for row in hosts.values() if fresh(row.get('attempted_at'))]
    counts['fresh_attempt_count'] = len(attempts)
    # Counts can change before the snapshot itself expires when a carried-forward
    # success or an older attempt crosses its own existing freshness threshold.
    deadlines = [expiry, *(row['observed_at'] + STALE_AFTER_S for row in successes),
                 *(ts + STALE_AFTER_S for ts in attempts)]
    result['counts_valid_until_epoch'] = min(deadlines)
    return result
