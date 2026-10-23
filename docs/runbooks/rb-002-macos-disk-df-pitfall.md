# rb-002 macOS 看磁盘必须看数据卷

**发现**:2026-10-23,在 mini 上 `df -h /` 显示已用 18%(13Gi / 460Gi),而真实数据卷已用 **86%**(可用仅约 62Gi)。

## 原因

macOS 的 `/` 是只读的**系统卷快照**,用户数据在 `/System/Volumes/Data`。`df /` 反映的是系统卷,会严重低估占用。

## 正确做法

```sh
df -h /System/Volumes/Data        # 看这个
```

`tools/collect.py` 的探针在 macOS 上已固定取数据卷,Linux 取 `/`。

## 当前状况(2026-10-23)

| 机器 | 数据卷已用 |
|---|---|
| mini (control-01) | 86% |
| MBP (infer-01) | 82% |
| Studio (studio-01) | 12% |

阈值:warn 80% / crit 90%(`config/thresholds.toml`)。

## mini 的大头(仅供清理参考,删除前逐项确认)

`~/Documents` 60G(个人资料,不动)· `~/Library/Application Support` 41G(Claude 11G / Google 7G / TRAE 3.3G…)· `~/.local/share` 39G(模型等)· `~/.cache/uv` 15G(可重建)· `~/.bun` 10G · `~/mac-local-ai-mini-2026-10-13` 6.9G。
