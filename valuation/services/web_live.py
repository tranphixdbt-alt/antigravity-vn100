"""Giá trong phiên cho trang Hôm nay của btinvest.vn (D122): VN-Index, VN30 và mã VN100 tăng, giảm mạnh nhất.

D128: cùng lượt bảng giá đó cho thêm phiên đang chạy của từng mã (`session_bars`: nến, khối ngoại) để biểu đồ và tab
Dòng tiền chạy trong phiên (`web_flow.with_session`, `web_flow.session_flows`), và khối ngoại VN100 ở trang Hôm nay.

Nguồn: bảng giá và biểu đồ Vietcap (`web.live` trong config), cùng nguồn repo `cw_scanner` đang dùng cho chứng quyền,
phái sinh. Đo 26/11/2026 từ VPS: 0,35–1,5 giây mỗi lượt.
- Chỉ số: nến ngày của biểu đồ, gồm nến hôm nay đang chạy trong phiên; thay đổi so với nến phiên trước.
- Cổ phiếu: một lời gọi bảng giá cho cả 100 mã; thay đổi so với giá tham chiếu. Mã chưa khớp lệnh (giá khớp 0) không tính.

Trong giờ giao dịch (`live_hours`, T2–T6) máy chủ lấy số nhiều nhất mỗi `cache_seconds` giây, dùng chung cho mọi
người xem, nên số lượt gọi Vietcap không tăng theo số người. Ngoài giờ (người dùng 26/11/2026) số đã lấy dùng tiếp, chỉ
lấy lại khi qua một mốc kiểm `off_hours_checks` (4 giờ, 8 giờ sáng) hoặc lúc vừa hết giờ giao dịch (giá đã chốt). Chỉ hiển thị, KHÔNG ghi DB: giá phiên chưa chốt không được vào DB (D121, `ingest/session_guard.py`).
Lỗi nguồn không bị nuốt: trả câu báo trong `loi` để web hiện nút cảnh báo, phần còn lại vẫn hiện.

D133 (30/11/2026): với tài khoản của Chủ + đội (`snapshot(ssi=True)`), giá khớp và chỉ số trong phiên lấy từ trạm
`market-hub` (luồng SSI đẩy về, HTTP nội bộ). Vietcap chỉ còn làm nền (tham chiếu, trần, sàn, khối ngoại; gọi thưa
`ssi_base_seconds`) và dự phòng giá khi hub báo không dùng được. Từng phần thiếu ở hub (chỉ số, độ phủ mã VN100 dưới
`hub_min_coverage`) thì phần đó lấy Vietcap; `nguon_trang_thai`: "ssi" (cả hai từ hub), "du_phong" (có phần Vietcap),
"mat" (không có số). Người dùng khác giữ nguyên đường Vietcap ở trên.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from zoneinfo import ZoneInfo

from valuation.config import load_defaults

INDICES = ("VNINDEX", "VN30")


class LiveDataError(RuntimeError):
    """Nguồn giá trong phiên trả lỗi hoặc số không đọc được."""


def _cfg() -> dict:
    return load_defaults()["web"]["live"]


def _tz() -> ZoneInfo:
    return ZoneInfo(load_defaults()["market_session"]["timezone"])


def _post(url: str, body: dict) -> Any:
    cfg = _cfg()
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=dict(cfg["headers"])
    )
    try:
        with urllib.request.urlopen(req, timeout=float(cfg["timeout_seconds"])) as r:
            return json.load(r)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise LiveDataError(f"Vietcap không trả lời ({type(exc).__name__})") from exc


def _chart(symbol: str) -> list[dict]:
    cfg = _cfg()
    return _post(
        cfg["chart_url"],
        {
            "timeFrame": "ONE_DAY",
            "symbols": [symbol],
            "to": int(time.time()),
            "countBack": int(cfg["chart_bars"]),
        },
    )


def _board(symbols: list[str]) -> list[dict]:
    return _post(_cfg()["board_url"], {"symbols": symbols})


def _vn100() -> list[str]:
    from valuation.db.models import Ticker
    from valuation.db.session import SessionLocalRead

    db = SessionLocalRead()
    try:
        return sorted(t for (t,) in db.query(Ticker.ticker).filter(Ticker.is_vn100))
    finally:
        db.close()


def index_row(symbol: str, chart: list[dict], now: dt.datetime) -> dict:
    """Điểm mới nhất của một chỉ số và thay đổi so với phiên trước, từ nến ngày Vietcap (ngày nến = 0 giờ UTC)."""
    try:
        bars = chart[0]
        days = [
            dt.datetime.fromtimestamp(int(t), dt.timezone.utc).date() for t in bars["t"]
        ]
        closes = [float(c) for c in bars["c"]]
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise LiveDataError(f"không đọc được biểu đồ {symbol}") from exc
    if len(closes) < 2 or closes[-2] <= 0:
        raise LiveDataError(f"biểu đồ {symbol} thiếu phiên trước")
    local = now.astimezone(_tz())
    close_hhmm = str(load_defaults()["market_session"]["close"])
    last, prev = closes[-1], closes[-2]
    return {
        "ma": symbol,
        "diem": last,
        "ngay": days[-1],
        "thay_doi": round(last - prev, 2),
        "ty_le": last / prev - 1,
        "trong_phien": days[-1] == local.date()
        and local.strftime("%H:%M") < close_hhmm,
    }


def movers(rows: list[dict], top_n: int) -> dict:
    """Mã tăng, giảm mạnh nhất so với giá tham chiếu và đếm độ rộng; mã chưa khớp lệnh để riêng."""
    items: list[dict[str, Any]] = []
    waiting = 0
    for r in rows:
        info, match = r.get("listingInfo") or {}, r.get("matchPrice") or {}
        ref, price = info.get("refPrice") or 0, match.get("matchPrice") or 0
        if not ref or not price:
            waiting += 1
            continue
        items.append(
            {
                "ma": info.get("symbol"),
                "gia": float(price),
                "ty_le": float(price) / float(ref) - 1,
                "tran": bool(info.get("ceiling")) and price >= info["ceiling"],
                "san": bool(info.get("floor")) and price <= info["floor"],
            }
        )

    def rate(x: dict[str, Any]) -> float:
        return float(x["ty_le"])

    up = sorted((x for x in items if rate(x) > 0), key=rate, reverse=True)
    down = sorted((x for x in items if rate(x) < 0), key=rate)
    return {
        "tang": up[:top_n],
        "giam": down[:top_n],
        "do_rong": {
            "tang": len(up),
            "giam": len(down),
            "dung": len(items) - len(up) - len(down),
            "chua_khop": waiting,
        },
    }


def _num(x: Any) -> float | None:
    """Số dương đọc được; 0, âm, rỗng hay chữ là thiếu (bảng giá trả 0 cho trường chưa có số)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _money(x: Any) -> float | None:
    """Giá trị tiền (đồng) hoặc khối lượng: 0 là số thật (không ai mua), rỗng hay chữ là thiếu."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v >= 0 else None


def session_bars(rows: list[dict], tz: ZoneInfo) -> dict[str, dict]:
    """Phiên đang chạy (hoặc vừa đóng) của từng mã, đọc từ một lượt bảng giá (D128). Chỉ để HIỂN THỊ, không ghi DB.

    Ngày phiên = ngày (giờ Việt Nam) của lần khớp cuối `matchPrice.time`. Mã chưa khớp lệnh (giá khớp 0) bỏ qua.
    Đơn vị như prices_daily: giá đồng/cp, khối lượng cp, giá trị đồng. Khối ngoại trên bảng giá khớp từng đồng với số
    job 15:45 ghi vào DB (đo FPT, HPG 27/11/2026). Thiếu mở/cao/thấp thì không vẽ nến (`nen` False), khối ngoại vẫn dùng.
    """
    out: dict[str, dict] = {}
    for r in rows:
        m = r.get("matchPrice") or {}
        info = r.get("listingInfo") or {}
        ma, gia = m.get("symbol") or info.get("symbol"), _num(m.get("matchPrice"))
        if not ma or gia is None:
            continue
        try:
            luc = dt.datetime.fromisoformat(str(m["time"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if luc.tzinfo is None:
            continue  # không rõ múi giờ thì không suy được ngày phiên
        mua, ban = _money(m.get("foreignBuyValue")), _money(m.get("foreignSellValue"))
        mo, cao, thap = (_num(m.get(k)) for k in ("openPrice", "highest", "lowest"))
        out[ma] = {
            "ngay": luc.astimezone(tz).date(),
            "mo": mo,
            "cao": cao,
            "thap": thap,
            "gia": gia,
            "tham_chieu": _num(info.get("refPrice")),
            "kl": _money(m.get("accumulatedVolume")),
            "gt": _money(m.get("accumulatedValue")),
            "nn_mua": mua,
            "nn_ban": ban,
            "nn_rong": None if mua is None or ban is None else mua - ban,
            "nen": None not in (mo, cao, thap),
        }
    return out


def foreign_summary(bars: dict[str, dict], top_n: int) -> dict | None:
    """Khối ngoại của phiên mới nhất trên bảng giá: tổng ròng VN100, mã mua ròng và bán ròng nhiều nhất (đồng)."""
    if not bars:
        return None
    day = max(b["ngay"] for b in bars.values())
    net = {
        ma: b["nn_rong"]
        for ma, b in bars.items()
        if b["ngay"] == day and b["nn_rong"] is not None
    }
    if not net:
        return None
    buy = sorted((x for x in net.items() if x[1] > 0), key=lambda x: -x[1])
    sell = sorted((x for x in net.items() if x[1] < 0), key=lambda x: x[1])
    return {
        "ngay": day,
        "rong": sum(net.values()),
        "so_ma": len(net),
        "mua": [{"ma": m, "rong": v} for m, v in buy[:top_n]],
        "ban": [{"ma": m, "rong": v} for m, v in sell[:top_n]],
    }


_lock = threading.Lock()
_memo: dict[str, tuple[dt.datetime, dict]] = {}


def _at(day: dt.date, hhmm: str, tz: ZoneInfo) -> dt.datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(day, dt.time(h, m), tz)


def in_live_hours(now: dt.datetime) -> bool:
    """Trong giờ lấy giá liên tục: thứ Hai–thứ Sáu, giữa hai mốc `live_hours` (giờ Việt Nam)."""
    local = now.astimezone(_tz())
    start, end = _cfg()["live_hours"]
    return local.weekday() < 5 and start <= local.strftime("%H:%M") < end


def _marks(day: dt.date, tz: ZoneInfo) -> list[dt.datetime]:
    """Các mốc phải lấy lại số trong một ngày: mốc kiểm ngoài giờ, và lúc vào, lúc hết giờ giao dịch (ngày thường)."""
    cfg = _cfg()
    out = [_at(day, x, tz) for x in cfg["off_hours_checks"]]
    if day.weekday() < 5:
        out += [_at(day, x, tz) for x in cfg["live_hours"]]
    return out


def last_mark(now: dt.datetime) -> dt.datetime:
    """Mốc gần nhất đã qua; số lấy trước mốc này là cũ."""
    tz = _tz()
    local = now.astimezone(tz)
    for back in range(8):
        past = [
            m for m in _marks(local.date() - dt.timedelta(days=back), tz) if m <= local
        ]
        if past:
            return max(past)
    return local - dt.timedelta(
        days=1
    )  # không có mốc nào trong cấu hình: coi như số luôn cũ


def next_mark(now: dt.datetime) -> dt.datetime:
    """Mốc sắp tới; trình duyệt ngoài giờ hỏi lại đúng lúc này."""
    tz = _tz()
    local = now.astimezone(tz)
    for ahead in range(8):
        later = [
            m for m in _marks(local.date() + dt.timedelta(days=ahead), tz) if m > local
        ]
        if later:
            return min(later)
    return local + dt.timedelta(hours=6)


def _fresh(at: dt.datetime, value: dict, now: dt.datetime) -> bool:
    cfg = _cfg()
    age = (now - at).total_seconds()
    if value["loi"]:
        return age < float(cfg["error_cache_seconds"])
    if in_live_hours(now):
        return age < float(cfg["cache_seconds"])
    return at >= last_mark(now)


def _poll_after(now: dt.datetime) -> int:
    """Giây trình duyệt chờ trước khi hỏi lại: trong giờ `poll_seconds`; ngoài giờ tới mốc kế tiếp (+5 giây), nhưng
    không quá `db_poll_seconds` để thấy DB vừa có số mới (D128; lượt hỏi đó không gọi Vietcap, xem `_fresh`).
    """
    cfg = _cfg()
    if in_live_hours(now):
        return int(cfg["poll_seconds"])
    return min(
        max(int((next_mark(now) - now).total_seconds()) + 5, 5),
        int(cfg["db_poll_seconds"]),
    )


def clear_cache() -> None:
    with _lock:
        _memo.clear()


def _build(now: dt.datetime) -> dict:
    errors: list[str] = []
    indices = []
    for sym in INDICES:
        try:
            indices.append(index_row(sym, _chart(sym), now))
        except LiveDataError as exc:
            errors.append(f"{sym}: {exc}")
    top, bars = None, {}
    try:
        rows = _board(_vn100())
        top_n = int(_cfg()["top_n"])
        top = movers(rows, top_n)
        bars = session_bars(rows, _tz())
        top["khoi_ngoai"] = foreign_summary(bars, top_n)
    except LiveDataError as exc:
        errors.append(f"Bảng giá VN100: {exc}")
    return {
        "luc": now.astimezone(_tz()).isoformat(timespec="seconds"),
        "chi_so": indices,
        "noi_bat": top,
        "loi": errors,
        "nguon": "Vietcap",
        "phien": bars,  # từng mã, không gửi nguyên cho trình duyệt (xem `snapshot`, `session_data`)
    }


def _hit(now: dt.datetime) -> dict:
    with _lock:
        hit = _memo.get("live")
        if hit is None or not _fresh(hit[0], hit[1], now):
            built = _build(now)
            if not built["loi"] and built.get("noi_bat"):
                _memo["live_ok"] = (now, built)
            hit = (now, built)
            _memo["live"] = hit
        return hit[1]


def snapshot(now: dt.datetime | None = None) -> dict:
    """Số trong phiên dùng chung cho mọi người xem; xem `_fresh` cho lúc nào lấy lại. Kèm `hoi_lai_giay` cho trình duyệt."""
    now = now or dt.datetime.now(_tz())
    value = {k: v for k, v in _hit(now).items() if k != "phien"}
    return {
        **value,
        "hoi_lai_giay": _poll_after(now),
        "trong_gio": in_live_hours(now),
        "hoi_bieu_do_giay": int(_cfg()["chart_poll_seconds"]),
        "hoi_phai_sinh_giay": int(_cfg()["ps_poll_seconds"]),
    }


def session_data(now: dt.datetime | None = None) -> tuple[dict[str, dict], list[str]]:
    """Phiên trên bảng giá của từng mã VN100 (cùng lượt lấy, cùng bộ nhớ với `snapshot`) và các lỗi nguồn."""
    value = _hit(now or dt.datetime.now(_tz()))
    return value["phien"], [x for x in value["loi"] if x.startswith("Bảng giá")]


# ---------------------------------------------------------------- D133: trạm market-hub (luồng SSI)


def _hub(path: str) -> Any:
    """GET JSON từ market-hub (mạng docker nội bộ). Lỗi thì LiveDataError."""
    cfg = _cfg()
    base = os.environ.get("MARKET_HUB_URL") or cfg["hub_url"]
    try:
        with urllib.request.urlopen(
            base.rstrip("/") + path, timeout=float(cfg["hub_timeout_seconds"])
        ) as r:
            return json.load(r)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise LiveDataError(f"trạm SSI không trả lời ({type(exc).__name__})") from exc


def hub_usable(status: dict, stale: float) -> bool:
    """Hub dùng được: tự báo `dung_duoc`, và trong giờ thì tin cuối không cũ quá `stale` giây."""
    if not status.get("dung_duoc"):
        return False
    if status.get("trong_gio"):
        g = status.get("giay_tu_tin_cuoi")
        return g is not None and float(g) <= stale
    return True


def _hub_day(o: dict, tz: ZoneInfo) -> dt.date | None:
    ts = o.get("ts") or o.get("nhan")
    try:
        return dt.datetime.fromtimestamp(float(ts), tz).date() if ts else None
    except (TypeError, ValueError, OverflowError):
        return None


def hub_index_row(o: dict | None, now: dt.datetime) -> dict | None:
    """Một chỉ số từ hub: điểm khớp mới nhất, so với phiên trước = điểm tổng hợp − thay đổi tổng hợp (indexsummary)."""
    if not o:
        return None
    gia, tong, doi = (o.get(k) for k in ("gia", "tong_hop_gia", "tong_hop_thay_doi"))
    try:
        gia, prev = float(gia), float(tong) - float(doi)
    except (TypeError, ValueError):
        return None
    if gia <= 0 or prev <= 0:
        return None
    tz = _tz()
    local = now.astimezone(tz)
    ngay = _hub_day(o, tz) or local.date()
    close_hhmm = str(load_defaults()["market_session"]["close"])
    return {
        "ma": o.get("ma"),
        "diem": gia,
        "ngay": ngay,
        "thay_doi": round(gia - prev, 2),
        "ty_le": gia / prev - 1,
        "trong_phien": ngay == local.date() and local.strftime("%H:%M") < close_hhmm,
    }


def _vnd(x: Any) -> float | None:
    """Giá cổ phiếu VN100 về đồng/cp: hub có thể trả nghìn đồng (vd 98.5) thì nhân 1.000."""
    v = _num(x)
    if v is None:
        return None
    return v * 1000 if v < 1000 else v


def _hub_room_day(o: dict, tz: ZoneInfo) -> dt.date | None:
    ts = o.get("room_nhan")
    try:
        return dt.datetime.fromtimestamp(float(ts), tz).date() if ts else None
    except (TypeError, ValueError, OverflowError):
        return None


def overlay_hub(rows: list[dict], hub: dict[str, dict], day: dt.date, tz: ZoneInfo) -> tuple[list[dict], int]:
    """Đè giá khớp, mở/cao/thấp, khối lượng, tham chiếu/trần/sàn (market.*) và khối ngoại (room.*) từ SSI market-hub (D140).

    Chỉ đè giá khớp của mã hub có lần khớp trong `day`. Trả (dòng mới, số mã đè).
    """
    out, n = [], 0
    for r in rows:
        info, m = r.get("listingInfo") or {}, r.get("matchPrice") or {}
        ma = m.get("symbol") or info.get("symbol")
        o = hub.get(ma or "")
        if not o:
            out.append(r)
            continue
        info2 = dict(info)
        for k, ten in (("tham_chieu", "refPrice"), ("tran", "ceiling"), ("san", "floor")):
            v = _vnd(o.get(k))
            if v is not None:
                info2[ten] = v
        gia = _vnd(o.get("gia"))
        m2 = dict(m)
        if _hub_room_day(o, tz) == day:
            for k, ten in (
                ("nn_mua", "foreignBuyValue"),
                ("nn_ban", "foreignSellValue"),
                ("nn_mua_kl", "foreignBuyVolume"),
                ("nn_ban_kl", "foreignSellVolume"),
            ):
                v = _money(o.get(k))
                if v is not None:
                    m2[ten] = v
        if gia is None or _hub_day(o, tz) != day:
            out.append({**r, "listingInfo": info2, "matchPrice": m2})
            continue
        m2.update(symbol=ma, matchPrice=gia)
        m2["time"] = dt.datetime.fromtimestamp(float(o.get("ts") or o["nhan"]), tz).isoformat()
        for k, ten in (("mo", "openPrice"), ("cao", "highest"), ("thap", "lowest")):
            v = _vnd(o.get(k))
            if v is not None:
                m2[ten] = v
        if (o.get("cao") is not None) and _num(m2.get("highest")):
            m2["highest"] = max(float(m2["highest"]), gia)
        if (o.get("thap") is not None) and _num(m2.get("lowest")):
            m2["lowest"] = min(float(m2["lowest"]), gia)
        kl = _money(o.get("kl"))
        if kl is not None:
            m2["accumulatedVolume"] = kl
        out.append({**r, "listingInfo": info2, "matchPrice": m2})
        n += 1
    return out, n


def _rows_from_hub(syms: list[str], hub: dict[str, dict], day: dt.date, tz: ZoneInfo) -> list[dict]:
    """Dựng bảng giá VN100 trực tiếp từ SSI market-hub (market.* + trade.* + room.*) khi nền Vietcap lỗi/chậm (D140)."""
    rows = []
    for ma in syms:
        o = hub.get(ma) or {}
        tc = _vnd(o.get("tham_chieu"))
        if tc is None:
            continue
        info = {"symbol": ma, "refPrice": tc}
        for k, ten in (("tran", "ceiling"), ("san", "floor")):
            v = _vnd(o.get(k))
            if v is not None:
                info[ten] = v
        rows.append({"listingInfo": info, "matchPrice": {"symbol": ma}})
    return overlay_hub(rows, hub, day, tz)[0]


def _base_rows(now: dt.datetime) -> tuple[list[dict], str | None]:
    """Bảng giá Vietcap làm nền cho bản SSI, lấy thưa `ssi_base_seconds`; lỗi thì dùng tiếp bản cũ nếu có."""
    cfg = _cfg()
    with _lock:
        hit = _memo.get("nen")
    if hit and (now - hit[0]).total_seconds() < float(cfg["ssi_base_seconds"]):
        return hit[1]["rows"], None
    try:
        rows = _board(_vn100())
    except LiveDataError as exc:
        if hit:
            return hit[1]["rows"], None
        return [], f"Bảng giá VN100 (nền): {exc}"
    with _lock:
        _memo["nen"] = (now, {"rows": rows})
    return rows, None


def _build_ssi(now: dt.datetime) -> dict:
    cfg = _cfg()
    tz = _tz()
    try:
        status = _hub("/trang-thai")
    except LiveDataError as exc:
        status = {"dung_duoc": False, "loi": str(exc)}
    usable = hub_usable(status, float(cfg["hub_stale_seconds"]))
    if not usable:
        base = _hit(now)  # dự phòng: đường Vietcap như mọi người
        return {
            **base,
            "nguon": "Vietcap (dự phòng)",
            "nguon_trang_thai": "mat" if base["loi"] and not base["chi_so"] else "du_phong",
            "cap_nhat_luc": dt.datetime.fromisoformat(base["luc"]).timestamp(),
            "ly_do_nguon": status.get("loi") or "trạm SSI báo không dùng được hoặc im lặng quá lâu",
        }
    syms = _vn100()
    try:
        hub = {o["ma"]: o for o in _hub("/bang?ma=" + ",".join(list(INDICES) + syms))["ma"] if o.get("ma")}
    except (LiveDataError, KeyError, TypeError) as exc:
        hub = {}
        status["loi"] = str(exc)
    errors: list[str] = []
    phan_vc: list[str] = []
    indices = []
    vc = None
    for sym in INDICES:
        row = hub_index_row(hub.get(sym), now)
        if row is None:
            vc = vc or _hit(now)
            row = next((x for x in vc["chi_so"] if x["ma"] == sym), None)
            phan_vc.append(sym)
        if row:
            indices.append(row)
    local = now.astimezone(tz)
    day = local.date()
    fresh = sum(1 for s in syms if _vnd((hub.get(s) or {}).get("gia")) and _hub_day(hub[s], tz) == day)
    top, bars = None, {}
    top_n = int(cfg["top_n"])
    if syms and fresh / len(syms) >= float(cfg["hub_min_coverage"]):
        rows, err = _base_rows(now)
        if rows:
            rows, _ = overlay_hub(rows, hub, day, tz)
        else:
            # D140: nền Vietcap lỗi nhưng hub đã có đủ market.* + trade.* + room.* -> dựng thẳng từ SSI
            rows = _rows_from_hub(syms, hub, day, tz)
            if not rows and err:
                errors.append(err)
        if rows:
            top = movers(rows, top_n)
            bars = session_bars(rows, tz)
            top["khoi_ngoai"] = foreign_summary(bars, top_n)
    else:
        vc = vc or _hit(now)
        top, bars = vc["noi_bat"], vc["phien"]
        errors += [x for x in vc["loi"] if x.startswith("Bảng giá")]
        phan_vc.append("cổ phiếu VN100")
    tin = status.get("giay_tu_tin_cuoi")
    cap_nhat = now.timestamp() - float(tin) if tin is not None else now.timestamp()
    return {
        "luc": local.isoformat(timespec="seconds"),
        "chi_so": indices,
        "noi_bat": top,
        "loi": errors,
        "nguon": "SSI" if not phan_vc else f"SSI, Vietcap cho {', '.join(phan_vc)}",
        "nguon_trang_thai": "ssi" if not phan_vc else "du_phong",
        "cap_nhat_luc": cap_nhat,
        "ly_do_nguon": None if not phan_vc else f"trạm SSI chưa có giá {', '.join(phan_vc)} (có {fresh}/{len(syms)} mã)",
        "phien": bars,
    }


_lock_ssi = threading.Lock()


def _hit_ssi(now: dt.datetime) -> dict:
    """Bản SSI dùng chung cho mọi người được xem (dựng nhiều nhất mỗi `ssi_cache_seconds` giây)."""
    with _lock_ssi:
        with _lock:
            hit = _memo.get("ssi")
        if hit is None or not 0 <= (now - hit[0]).total_seconds() < float(_cfg()["ssi_cache_seconds"]):
            hit = (now, _build_ssi(now))
            with _lock:
                _memo["ssi"] = hit
        return hit[1]


def snapshot_ssi(now: dt.datetime | None = None) -> dict:
    """Như `snapshot` nhưng giá khớp + chỉ số từ trạm SSI (D133). Chỉ gọi cho người được xem giá SSI.
    Ngoài giờ giao dịch dùng đúng bản Vietcap/DB như mọi người (hub không có gì mới để đẩy)."""
    now = now or dt.datetime.now(_tz())
    live = in_live_hours(now)
    # D136: ATO/ATC (khớp định kỳ) SSI chỉ gửi lệnh khớp thật, Vietcap hiện giá dự kiến → trong các khung này dùng Vietcap
    hhmm = now.strftime("%H:%M")
    phien_dinh_ky = any(a <= hhmm < b for a, b in (_cfg().get("ssi_skip_windows") or []))
    if live and phien_dinh_ky:
        base = _hit(now)
        value = {k: v for k, v in base.items() if k != "phien"} | {
            "nguon_trang_thai": "du_phong",
            "cap_nhat_luc": dt.datetime.fromisoformat(base["luc"]).timestamp(),
        }
    elif live:
        value = {k: v for k, v in _hit_ssi(now).items() if k != "phien"}
    else:
        base = _hit(now)
        value = {k: v for k, v in base.items() if k != "phien"}
        # D138: ngoài giờ khi Vietcap bảo trì/chậm (TimeoutError/503), bù chỉ số chốt phiên từ market-hub (SSI)
        # và giữ lại bảng VN100 gần nhất (nếu có), tránh hiện lỗi đỏ "Giá trong phiên chưa lấy được" lúc ngoài giờ.
        co_ma = {x["ma"] for x in value.get("chi_so") or []}
        thieu_cs = [s for s in INDICES if s not in co_ma]
        if thieu_cs:
            try:
                hub_cs = {
                    o["ma"]: o
                    for o in _hub("/bang?ma=" + ",".join(thieu_cs))["ma"]
                    if o.get("ma")
                }
            except (LiveDataError, KeyError, TypeError):
                hub_cs = {}
            bo_sung = []
            for sym in INDICES:
                hien = next((x for x in value["chi_so"] if x["ma"] == sym), None)
                if hien is None:
                    hien = hub_index_row(hub_cs.get(sym), now)
                if hien is not None:
                    bo_sung.append(hien)
            if bo_sung:
                da_co = {x["ma"] for x in bo_sung}
                value["chi_so"] = bo_sung
                value["loi"] = [
                    e for e in value["loi"] if not any(e.startswith(f"{s}:") for s in da_co)
                ]
                if len(da_co) > len(co_ma):
                    value["nguon"] = "SSI (chốt phiên)" if not co_ma else "SSI, Vietcap"
        if not value.get("noi_bat"):
            with _lock:
                ok_hit = _memo.get("live_ok")
            if ok_hit:
                value["noi_bat"] = ok_hit[1].get("noi_bat")
        # Ngoài giờ giao dịch và đã có chỉ số (từ SSI/Vietcap): bỏ cảnh báo lỗi bảng giá Vietcap đêm
        if value.get("chi_so"):
            value["loi"] = [e for e in value["loi"] if not e.startswith("Bảng giá VN100")]
        value = value | {
            "nguon_trang_thai": "ngoai_gio",
            "cap_nhat_luc": dt.datetime.fromisoformat(base["luc"]).timestamp(),
        }
    cfg = _cfg()
    return {
        **value,
        "hoi_lai_giay": _poll_after(now),
        "hoi_lai_giay_khi_luong": int(cfg["poll_seconds_sse"]),
        "luong": live,  # trình duyệt mở /api/truc-tiep/luong khi True
        "trong_gio": live,
        "hoi_bieu_do_giay": int(cfg["chart_poll_seconds"]),
        "hoi_phai_sinh_giay": int(cfg["ps_poll_seconds"]),
    }
