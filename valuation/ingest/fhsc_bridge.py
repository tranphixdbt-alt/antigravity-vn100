"""Cầu nối FHSC (vnstock thế hệ 6) cho job hằng ngày (D95).

Thế hệ 6 không cài chung được với dòng 4.x của app (cùng tên gói), nên `scripts/fhsc_fetch.py` chạy bằng
python của `~/.venv_6x`, tải cả rổ trong MỘT tiến trình (khởi động vnstock 6 mất ~5 s) rồi trả JSON. Kết quả
nằm trong bộ đệm có hạn; `vnstock_client`/`market_client` lấy từ đây trước, không có thì gọi VCI như cũ.
Ghi DB vẫn do code hiện tại làm. Chỉ job gọi `prefetch`; nút "Tải mới" trong app vẫn đi VCI (nhanh hơn).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from valuation.config import PROJECT_ROOT, load_defaults
from valuation.ingest.session_guard import drop_unfinished_session

logger = logging.getLogger(__name__)
SCRIPT = PROJECT_ROOT / "scripts" / "fhsc_fetch.py"
VN = ZoneInfo("Asia/Ho_Chi_Minh")
_CACHE: dict[tuple[str, str], tuple[str, dt.datetime, pd.DataFrame]] = {}


def _cfg() -> dict[str, Any]:
    return load_defaults().get("fhsc") or {}


def _now() -> dt.datetime:
    return dt.datetime.now(VN)


def in_service_hours(now: dt.datetime) -> bool:
    start, end = _cfg()["service_hours"]
    return start <= now.astimezone(VN).strftime("%H:%M") < end


FIN_KINDS = ("fin_BS", "fin_IS", "fin_CF")  # D130: BCTC quý dạng dọc FHSC


def _frame(item: dict[str, Any]) -> pd.DataFrame:
    """Đưa về đúng dạng VCI: giá có `time` là ngày không múi giờ và đơn vị nghìn đồng; dòng tiền `time` là date.
    BCTC (D130) giữ dạng dọc FHSC (period, id, unit, value); `normalizer.unpivot_financials` đổi sang chỉ tiêu VCI."""
    if item["kind"] in FIN_KINDS:
        df = pd.DataFrame(item["rows"])
        missing = {"period", "id", "unit", "value"} - set(df.columns)
        if missing:
            raise ValueError(f"BCTC FHSC thiếu cột {sorted(missing)}")
        df.attrs.update(source="fhsc", template=item.get("template"))
        return df
    if item["kind"] == "prices" and item.get("profile") != "v5":
        # hồ sơ v6 đổi đơn vị bảng giá; chỉ v5 đã đối chiếu (S1) — không đoán hệ số quy đổi
        raise ValueError(f"hồ sơ cột {item.get('profile')!r} chưa được đối chiếu (chỉ nhận v5)")
    df = pd.DataFrame(item["rows"])
    if not df.empty:
        day = pd.to_datetime(df["time"], utc=True).dt.tz_convert(VN).dt.tz_localize(None).dt.normalize()
        df["time"] = day if item["kind"] == "prices" else day.dt.date
    df.attrs.update(source="fhsc", price_unit="thousand_VND")
    return df


def prefetch(
    starts: dict[str, str],
    kinds: list[str],
    now: dt.datetime | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Tải trước cho cả rổ. Trả {"ok": số (mã, loại) dùng được, "errors": {...}, "skipped": lý do hoặc None}.
    Mã lỗi/thiếu sẽ tự đi VCI khi run_ingest gọi client."""
    cfg = _cfg()
    now = now or _now()
    python = Path(cfg.get("python", "")).expanduser()
    skip = None
    if not cfg.get("jobs") or os.environ.get("VN100_FHSC_JOBS") == "0":  # conftest đặt =0: test không gọi mạng
        skip = "tắt trong config (fhsc.jobs)"
    elif not in_service_hours(now):
        skip = "ngoài giờ phục vụ FHSC " + "–".join(cfg["service_hours"])
    elif not python.exists():
        skip = f"chưa có {python} (vnstock thế hệ 6)"
    if skip:
        return {"ok": 0, "errors": {}, "skipped": skip, "foreign_zero_dates": []}
    req = {"starts": starts, "kinds": kinds} | {
        k: cfg[k] for k in ("min_interval_sec", "rate_limit_wait_sec", "rate_limit_retries")
    }
    try:
        proc = run(
            [str(python), str(SCRIPT)], input=json.dumps(req), capture_output=True, text=True,
            timeout=timeout or cfg["timeout_sec"], cwd=PROJECT_ROOT,
        )
    except subprocess.TimeoutExpired:
        return {"ok": 0, "errors": {}, "skipped": f"quá {timeout or cfg['timeout_sec']} s, dùng VCI", "foreign_zero_dates": []}
    ok, errors = 0, {}
    for line in proc.stdout.splitlines():
        item = json.loads(line)
        key = f"{item['ticker']}/{item['kind']}"
        if "error" in item:
            errors[key] = item["error"]
            continue
        try:
            # Phiên hôm nay chưa chốt: FHSC trả giá, khối ngoại, tự doanh trong ngày → bỏ, lượt sau lấy (lỗi
            # 18/11/2026 với dòng tiền, 25/11/2026 với giá). Sau giờ đóng phiên (D121) thì giữ: số đã chốt.
            df = _frame(item)
            if item["kind"] not in FIN_KINDS:
                df = drop_unfinished_session(df, now)
            _CACHE[(item["ticker"], item["kind"])] = (starts[item["ticker"]], now, df)
            ok += 1
        except ValueError as exc:
            errors[key] = str(exc)
    if proc.returncode != 0:
        errors["_tiến_trình"] = f"mã thoát {proc.returncode}: {proc.stderr[-300:]}"
    if errors:
        logger.warning("FHSC: %d lỗi, dùng VCI cho các mã đó: %s", len(errors), list(errors)[:10])
    zero = _drop_basket_zero_foreign()
    if zero:
        logger.warning("FHSC: khối ngoại trống cả rổ ở phiên %s, không ghi số 0", [d.isoformat() for d in zero])
    return {"ok": ok, "errors": errors, "skipped": None, "foreign_zero_dates": [d.isoformat() for d in zero]}


def basket_zero_dates(frames: list[pd.DataFrame], share: float, min_tickers: int) -> list[dt.date]:
    """Phiên mà ≥ `share` số mã có dòng phiên đó báo khối ngoại mua = bán = 0 (nguồn trống, lỗi FHSC 23/11/2026).

    Chỉ xét phiên có ít nhất `min_tickers` mã: một mã ít thanh khoản có thể thật sự không có giao dịch ngoại.
    """
    parts = [f[["time", "buy_val", "sell_val"]] for f in frames if not f.empty]
    if not parts:
        return []
    df = pd.concat(parts)
    zero = df["buy_val"].eq(0) & df["sell_val"].eq(0)  # NaN không tính là 0
    g = zero.groupby(df["time"]).agg(["mean", "size"])
    return sorted(g.index[(g["mean"] >= share) & (g["size"] >= min_tickers)])


def _drop_basket_zero_foreign() -> list[dt.date]:
    """Bỏ các phiên khối ngoại trống cả rổ khỏi bộ đệm, để không ghi số 0 giả; trả các phiên đó."""
    cfg = _cfg()
    keys = [k for k in _CACHE if k[1] == "foreign"]
    days = basket_zero_dates(
        [_CACHE[k][2] for k in keys], float(cfg["foreign_zero_share"]), int(cfg["foreign_zero_min_tickers"])
    )
    if days:
        for k in keys:
            start, at, df = _CACHE[k]
            if not df.empty:
                _CACHE[k] = (start, at, df[~df["time"].isin(days)].reset_index(drop=True))
    return days


def prefetch_financials(
    after: dict[str, dict[str, str]],
    now: dt.datetime | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict[str, Any]:
    """D130: tải trước BCTC quý từ FHSC. `after` = {mã: {"BS": "2026-Q2", ...}}: chỉ giữ kỳ MỚI HƠN kỳ cuối đã có
    trong DB của từng bảng (FHSC trả số đã soát xét/kiểm toán cho kỳ cũ; kỳ đã lưu không ghi đè — xem D130).
    Mỗi lời gọi ~20 s nên chia lô `financials_batch` mã, mỗi lô một tiến trình có hạn giờ riêng: lô quá giờ chỉ
    làm các mã của lô đó đi VCI."""
    cfg = _cfg()
    size = int(cfg.get("financials_batch", 10))
    # ~18 s/bảng (FHSC trả cả lịch sử, 12 trang; tham số limit không bớt lượt gọi — đo 28/11/2026) → trần số mã mỗi
    # đợt để vòng quét + xếp hạng không trễ quá; mã ngoài trần đi VCI như cũ.
    cap = int(cfg.get("financials_max_tickers", 40))
    tickers = sorted(after)[:cap]
    total: dict[str, Any] = {"ok": 0, "errors": {}, "skipped": None, "batches_skipped": [],
                             "over_cap": sorted(after)[cap:]}
    for i in range(0, len(tickers), size):
        part = tickers[i : i + size]
        kinds = sorted({f"fin_{s}" for t in part for s in after[t]})
        res = prefetch({t: "" for t in part}, kinds, now=now, run=run, timeout=cfg.get("financials_timeout_sec"))
        if res["skipped"]:
            total["batches_skipped"].append(f"{part[0]}…{part[-1]}: {res['skipped']}")
            if not res["skipped"].startswith("quá "):  # ngoài giờ / tắt / thiếu venv: các lô sau cũng vậy
                total["skipped"] = res["skipped"]
                break
            continue  # lô quá giờ: mã của lô này đi VCI, lô sau vẫn thử
        total["ok"] += res["ok"]
        total["errors"].update(res["errors"])
        for t in part:
            for kind in kinds:
                key = (t, kind)
                if key not in _CACHE:
                    continue
                stmt = kind[4:]
                if stmt in after[t]:
                    _, at, df = _CACHE[key]
                    _CACHE[key] = (after[t][stmt], at, df)  # mốc lọc kỳ của đúng bảng này
                else:
                    _CACHE.pop(key)  # bảng mã này không cần (tải kèm vì cùng lô)
    return total


def cached(ticker: str, kind: str, start: str) -> pd.DataFrame | None:
    """Phần đã tải từ `start` trở đi; None nếu chưa tải, tải từ ngày muộn hơn `start`, hoặc quá hạn bộ đệm.
    BCTC (D130): trả các kỳ mới hơn kỳ đã có trong DB lúc tải (đặt bởi prefetch_financials); `start` bỏ qua."""
    hit = _CACHE.get((ticker, kind))
    if hit is None:
        return None
    fetched_from, at, df = hit
    if kind in FIN_KINDS:
        # Cả lượt tải BCTC + vòng quét 100 mã kéo dài hơn TTL giá → TTL riêng (mặc định 4 giờ)
        if (_now() - at).total_seconds() > _cfg().get("financials_cache_ttl_sec", 14400):
            return None
        out = df[df["period"].astype(str) > fetched_from].reset_index(drop=True) if fetched_from else df.copy()
        out.attrs.update(df.attrs)
        return out
    if fetched_from > start or (_now() - at).total_seconds() > _cfg()["cache_ttl_sec"]:
        return None
    return df[pd.to_datetime(df["time"]) >= pd.Timestamp(start)].copy() if not df.empty else df.copy()


def clear() -> None:
    _CACHE.clear()
