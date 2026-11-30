"""터미널 출력용 표 그리기 (한글 폭을 2칸으로 계산해 열을 맞춘다)."""
from __future__ import annotations

import math
import unicodedata
from typing import Iterable, Sequence


def disp_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _pad(s: str, width: int, align: str) -> str:
    gap = width - disp_width(s)
    if gap <= 0:
        return s
    if align == "r":
        return " " * gap + s
    if align == "c":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], aligns: str | None = None) -> str:
    rows = [list(map(str, r)) for r in rows]
    n = len(headers)
    aligns = aligns or ("l" + "r" * (n - 1))
    widths = [disp_width(h) for h in headers]
    for r in rows:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], disp_width(cell))
    sep = "  "
    lines = [sep.join(_pad(h, widths[i], "c" if aligns[i] != "l" else "l") for i, h in enumerate(headers))]
    lines.append(sep.join("─" * w for w in widths))
    for r in rows:
        lines.append(sep.join(_pad(c, widths[i], aligns[i]) for i, c in enumerate(r)))
    return "\n".join(lines)


def section(title: str) -> str:
    bar = "═" * max(10, disp_width(title) + 4)
    return f"\n{bar}\n  {title}\n{bar}"


def _bad(x) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def money(x, digits: int = 2) -> str:
    return "-" if _bad(x) else f"${x:,.{digits}f}"


def num(x, digits: int = 2) -> str:
    return "-" if _bad(x) else f"{x:,.{digits}f}"


def pct(x, digits: int = 1, signed: bool = False) -> str:
    if _bad(x):
        return "-"
    return f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"


def mult(x) -> str:
    return "-" if _bad(x) else f"{x:.2f}x"


def ratio(x) -> str:
    if _bad(x):
        return "-"
    if math.isinf(x):
        return "∞" if x > 0 else "-∞"
    return f"{x:.2f}"


def pnl(dollars, ratio) -> str:
    if _bad(dollars):
        return "-"
    sign = "+" if dollars >= 0 else "-"
    return f"{sign}${abs(dollars):,.0f} ({ratio * 100:+.0f}%)"
