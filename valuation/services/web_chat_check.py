"""Kiểm số tự động cho góc chat "Hỏi Ếch" (D150, mục 5 của kb đề xuất "trợ lý dữ liệu", Chủ chốt 03/12/2026).

Mọi con số trong câu trả lời của AI (giá, %, tỷ đồng, ngày, giờ…) phải có trong DỮ LIỆU công cụ vừa trả (đúng đoạn JSON
đã gửi cho AI) hoặc trong câu hỏi. Cho phép làm tròn theo số chữ số người viết dùng (24.250 đ khớp 24.248,6; 1,2 tỷ khớp
1.234.000.000 đồng), đổi đơn vị tỷ/triệu/nghìn, % ↔ phần thập phân (−45,8% khớp −0,458) và bỏ dấu (giảm 2,8% khớp −2,8).
Không đoán phép tính: số AI tự cộng trừ ra mà dữ liệu không có thì coi là lệch.

Số nguyên nhỏ (0–10) không kèm đơn vị tiền/%/điểm không kiểm (đếm "3 mã", "4 tiêu chí" xuất hiện khắp nơi, dễ báo nhầm);
số dính chữ (VN30, RSI14, CVRE2609, MA20) là tên, không phải số.
"""

from __future__ import annotations

import bisect
import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

_NUM = re.compile(r"[+\-−–]?\d+(?:[.,]\d+)*")
_DATE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?(?![\d/])")
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_TIME = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:])")
_UNIT = re.compile(
    r"\s*(%|đồng|đ\b|đ(?=\W|$)|điểm|tỷ|tỉ|triệu|nghìn|ngàn|phiên|ngày|lần|mã|cp|cổ phiếu|CW|quỹ|hợp đồng|năm|tháng|tuần)",
    re.IGNORECASE,
)
_SCALE = {"tỷ": 1e9, "tỉ": 1e9, "triệu": 1e6, "nghìn": 1e3, "ngàn": 1e3}
_MONEYISH = {"%", "đồng", "đ", "điểm", "tỷ", "tỉ", "triệu", "nghìn", "ngàn"}
_SENT = re.compile(r"(?<=[.!?;])\s+|\n+")
REL_TOL = 0.0015


def _is_wordch(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


@dataclass
class Token:
    raw: str
    kind: str  # so, ngay, gio
    values: tuple = ()
    decimals: int = 0
    unit: str = ""


def _parse_number(raw: str) -> list[tuple[float, int]]:
    """Các cách đọc một chuỗi số: kiểu Việt (1.736,89) và kiểu Anh (1,736.89 hay 45.6). Trả [(giá trị, số chữ số thập phân)]."""
    s = raw.replace("−", "-").replace("–", "-").lstrip("+")
    neg = s.startswith("-")
    s = s.lstrip("-")
    out: list[tuple[float, int]] = []

    def add(intpart: str, frac: str) -> None:
        try:
            v = float(f"{intpart}.{frac}" if frac else intpart)
        except ValueError:
            return
        out.append((-v if neg else v, len(frac)))

    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):  # 1.736,89
            a, b = s.rsplit(",", 1)
            add(a.replace(".", ""), b)
        else:  # 1,736.89
            a, b = s.rsplit(".", 1)
            add(a.replace(",", ""), b)
    elif "." in s:
        groups = s.split(".")
        if all(len(g) == 3 for g in groups[1:]):
            add("".join(groups), "")  # 24.250 = hai mươi tư nghìn
        if len(groups) == 2:
            add(groups[0], groups[1])  # 45.6 (AI viết kiểu Anh)
    elif "," in s:
        groups = s.split(",")
        if len(groups) == 2:
            add(groups[0], groups[1])  # 2,8
        if all(len(g) == 3 for g in groups[1:]):
            add("".join(groups), "")  # 1,234,567 kiểu Anh
    else:
        add(s, "")
    return out


def tokens(text: str) -> list[Token]:
    """Rút ngày, giờ, số (kèm đơn vị liền sau) khỏi một đoạn chữ."""
    found: list[Token] = []
    rest = text
    for m in _ISO_DATE.finditer(rest):
        found.append(Token(m.group(0), "ngay", (int(m.group(3)), int(m.group(2)), int(m.group(1)))))
    rest = _ISO_DATE.sub(" ", rest)
    for m in _DATE.finditer(rest):
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if 1 <= d <= 31 and 1 <= mo <= 12:
            found.append(Token(m.group(0), "ngay", (d, mo, int(y) if y else None)))
            rest = rest[: m.start()] + " " * len(m.group(0)) + rest[m.end():]
    for m in _TIME.finditer(rest):
        h, mi = int(m.group(1)), int(m.group(2))
        if h < 24 and mi < 60:
            found.append(Token(m.group(0), "gio", (h, mi)))
            rest = rest[: m.start()] + " " * len(m.group(0)) + rest[m.end():]
    for m in _NUM.finditer(rest):
        a, b = m.start(), m.end()
        raw = m.group(0)
        if raw[0] in "+-−–" and a > 0 and _is_wordch(rest[a - 1]):
            # "24.000–26.000": dấu nối giữa hai số, không phải dấu âm
            raw, a = raw[1:], a + 1
        if a > 0 and _is_wordch(rest[a - 1]):
            continue
        if b < len(rest) and _is_wordch(rest[b]) and rest[b] != "đ":
            continue
        um = _UNIT.match(rest, b)
        unit = um.group(1).lower() if um else ""
        if unit == "tỉ":
            unit = "tỷ"
        if unit == "đồng":
            unit = "đ"
        cands = _parse_number(raw.rstrip(".,"))
        if not cands:
            continue
        dec = max(d for _, d in cands)
        found.append(Token(raw, "so", tuple(cands), dec, unit))
    return found


@dataclass
class Pool:
    """Mọi số, ngày, giờ có trong dữ liệu đã gửi AI (và trong câu hỏi)."""

    nums: list[float] = field(default_factory=list)
    dates: set = field(default_factory=set)  # (ngày, tháng, năm)
    times: set = field(default_factory=set)  # (giờ, phút)
    years: set = field(default_factory=set)

    def finish(self) -> "Pool":
        self.nums = sorted(set(abs(x) for x in self.nums))
        return self

    def has_num(self, value: float, tol: float) -> bool:
        v = abs(value)
        i = bisect.bisect_left(self.nums, v - tol - 1e-9)
        return i < len(self.nums) and self.nums[i] <= v + tol + 1e-9


def pool_from_text(text: str, pool: Pool | None = None) -> Pool:
    """Đọc số trong một đoạn chữ hoặc JSON: số JSON (dấu chấm thập phân), số kiểu Việt trong chuỗi, ngày, giờ."""
    p = pool or Pool()
    for t in tokens(text):
        if t.kind == "ngay":
            d, mo, y = t.values
            p.dates.add((d, mo, y))
            if y:
                p.years.add(y)
        elif t.kind == "gio":
            p.times.add(t.values)
        else:
            for v, _ in t.values:
                p.nums.append(v)
    # số JSON có thể dính chữ (ví dụ "T19:07:13" của ISO, "rsi14": 55.2 vẫn đọc được qua tokens); thêm số trần JSON
    for m in re.finditer(r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w])", text):
        try:
            p.nums.append(float(m.group(0)))
        except ValueError:
            pass
    for m in re.finditer(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", text):
        p.times.add((int(m.group(4)), int(m.group(5))))
    return p


def build_pool(data_text: str, question: str, today: dt.date | None = None) -> Pool:
    p = pool_from_text(data_text)
    pool_from_text(question, p)
    today = today or dt.date.today()
    p.dates.add((today.day, today.month, today.year))
    p.years.add(today.year)
    return p.finish()


def _num_ok(t: Token, pool: Pool) -> bool:
    for v, dec in t.values:
        # làm tròn theo số chữ số đã viết, hoặc tới 0,15% (giá 24.248,6 đ viết 24.250 đ); 24.300 đ thì không
        step = max(0.5 * 10 ** (-dec), REL_TOL * abs(v))
        cands = [(v, step)]
        if t.unit in _SCALE:
            k = _SCALE[t.unit]
            cands.append((v * k, step * k))
            cands.append((v * k / 1e9, step * k / 1e9))  # số tiền ghi ở dữ liệu theo tỷ đồng
        if t.unit == "%":
            cands.append((v / 100, step / 100))
        if t.unit in ("đ",):
            cands.append((v / 1e9, step / 1e9))
        if any(pool.has_num(c, tol) for c, tol in cands):
            return True
    return False


def _skip(t: Token) -> bool:
    if t.kind != "so":
        return False
    v, dec = t.values[0]
    if dec == 0 and 0 <= abs(v) <= 10 and t.unit not in _MONEYISH:
        return True
    return False


def bad_tokens(text: str, pool: Pool) -> list[str]:
    """Các số trong `text` không khớp dữ liệu (chuỗi gốc như người đọc thấy)."""
    bad: list[str] = []
    for t in tokens(text):
        if _skip(t):
            continue
        if t.kind == "ngay":
            d, mo, y = t.values
            ok = any(
                pd == d and pm == mo and (y is None or py is None or py == y)
                for pd, pm, py in pool.dates
            )
        elif t.kind == "gio":
            ok = t.values in pool.times
        else:
            v = abs(t.values[0][0])
            if t.values[0][1] == 0 and 1990 <= v <= 2100 and not t.unit:
                ok = int(v) in pool.years or _num_ok(t, pool)
            else:
                ok = _num_ok(t, pool)
        if not ok:
            bad.append(t.raw.strip())
    return bad


def sentences(text: str) -> list[str]:
    return [s for s in _SENT.split(text or "") if s.strip()]


def drop_bad_sentences(text: str, pool: Pool) -> tuple[str, int]:
    """Bỏ câu còn số lệch; trả (đoạn còn lại, số câu bị bỏ)."""
    keep, dropped = [], 0
    for s in sentences(text):
        if bad_tokens(s, pool):
            dropped += 1
        else:
            keep.append(s.strip())
    return " ".join(keep), dropped


def count_numbers(text: str) -> int:
    return sum(1 for t in tokens(text) if not _skip(t))


def as_text(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(as_text(v) for v in value)
    return "" if value is None else str(value)
