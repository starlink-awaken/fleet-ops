"""把脚本降级到 Python 3.6：注解全部字符串化（等价于 future-annotations 的效果）。

## 为什么需要
aly = CentOS8 / Python 3.6.8。`from __future__ import annotations` 在 3.6
是 SyntaxError；去掉它以后注解会被**求值**，于是 `dict[int, str]` 在 3.6 报
`TypeError: 'type' object is not subscriptable`。

## 做法
用 AST 精确定位每个注解的范围（arg.annotation / FunctionDef.returns /
AnnAssign.annotation），再**从后往前**把它们包成字符串字面量。
加引号后 3.6 完全不会求值这些表达式 ⇒ 与 3.7+ 的 future 行为一致。

## 为什么不用正则
`X | None`、嵌套 `dict[tuple[str, int, str], dict]`、以及字典字面量的冒号
都会让正则误伤。AST 的位置是精确的。
"""
import ast


def _anns(tree: ast.AST) -> list[tuple[int, int]]:
    spans = []
    for n in ast.walk(tree):
        a = getattr(n, "annotation", None)
        if a is not None and hasattr(a, "lineno"):
            spans.append((a.lineno, a.col_offset, a.end_lineno, a.end_col_offset))
        r = getattr(n, "returns", None)
        if r is not None and hasattr(r, "lineno"):
            spans.append((r.lineno, r.col_offset, r.end_lineno, r.end_col_offset))
    return spans


def downgrade(src: str) -> str:
    import re
    src = re.sub(r"^from __future__ import annotations\n", "", src, flags=re.M)
    tree = ast.parse(src)
    spans = _anns(tree)
    if not spans:
        return src
    lines = src.splitlines(keepends=True)
    # 转成绝对偏移
    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln))

    def abs_pos(l, c):
        return offs[l - 1] + c

    reps = []
    for l1, c1, l2, c2 in spans:
        s, e = abs_pos(l1, c1), abs_pos(l2, c2)
        text = src[s:e]
        if text.startswith('"') or text.startswith("'"):
            continue  # 已字符串化
        reps.append((s, e, '"' + text.replace('"', '\\"') + '"'))
    # 从后往前替换
    out = src
    for s, e, rep in sorted(reps, reverse=True):
        out = out[:s] + rep + out[e:]

    # subprocess.run(capture_output=True) 是 3.7+ 的参数（3.6 报 TypeError）
    #   ⇒ 3.6 下展开成等价的 stdout/stderr=PIPE。
    #   text=True 在 3.6 存在（3.7 起别名 universal_newlines），不需改。
    out = out.replace("capture_output=True,",
                      "stdout=subprocess.PIPE, stderr=subprocess.PIPE,")
    # text=True 也是 3.7+（3.6 叫 universal_newlines=True）
    out = out.replace("text=True,", "universal_newlines=True,")
    out = out.replace(", text=True)", ", universal_newlines=True)")
    return out


