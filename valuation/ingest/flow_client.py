"""Client VCI cho flow_daily (B1, D73; D147 gọi thẳng API).

Gọi thẳng iq.vietcap.com.vn `company/{mã}/price-history` và `proprietary-history` (cùng hai API mà
vnstock_data từng gọi, D73). D147: gói vnstock_data bị khóa từ 10/11/2026 nên job tắt (D97), flow_daily
dừng ở phiên 12/11; nay đọc JSON gốc rồi đổi tên trường về đúng cột snake_case cũ (`PRICE_RAW`,
`PROP_RAW`) để `to_flow_frame` và hợp đồng bảng không đổi. Nguồn trả sẵn VND và cổ phiếu (đã kiểm
MCH 09/10: deal_value 9.641.185.650.000 = 9.641,19 tỷ).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlparse

import numpy as np
import pandas as pd

from valuation.config import load_defaults
from valuation.db.flow_models import MEASURE_COLUMNS

logger = logging.getLogger(__name__)

TICKER_RE = re.compile(r"^[A-Z0-9]{3}$")
_UNIT = {"vol": "volume", "val": "value"}
_KIND = {"match": "matched", "deal": "deal"}
_SIDES = ("buy", "sell", "net")

# cột flow_daily ← cột VCI price_history(get_all=True), vd fr_buy_match_val ← fr_buy_value_matched
PRICE_MAP: dict[str, str] = {
    "matched_vol": "matched_volume",
    "matched_val": "matched_value",
    "deal_vol": "deal_volume",
    "deal_val": "deal_value",
    **{
        f"fr_{s}_{k}_{u}": f"fr_{s}_{_UNIT[u]}_{_KIND[k]}"
        for s in _SIDES
        for k in _KIND
        for u in _UNIT
    },
    "fr_total_room": "fr_total_room",
    "fr_current_room": "fr_current_room",
    "fr_owned_pct": "fr_owned_percentage",
}

# cột flow_daily ← cột VCI prop_trade, vd prop_buy_deal_vol ← total_deal_buy_trade_volume
PROP_MAP: dict[str, str] = {
    f"prop_{s}_{k}_{u}": (
        f"total_{k}_trade_net_{_UNIT[u]}"
        if s == "net"
        else f"total_{k}_{s}_trade_{_UNIT[u]}"
    )
    for s in _SIDES
    for k in _KIND
    for u in _UNIT
}

# Đẳng thức total = khớp + thỏa thuận: (cột tổng, cột khớp, cột thỏa thuận)
PRICE_IDENTITIES: list[tuple[str, str, str]] = [
    ("total_volume", "matched_volume", "deal_volume"),
    ("total_value", "matched_value", "deal_value"),
    *[
        (
            f"fr_{s}_{_UNIT[u]}_total",
            PRICE_MAP[f"fr_{s}_match_{u}"],
            PRICE_MAP[f"fr_{s}_deal_{u}"],
        )
        for s in _SIDES
        for u in _UNIT
    ],
]
PROP_IDENTITIES: list[tuple[str, str, str]] = [
    (
        f"total_trade_net_{_UNIT[u]}" if s == "net" else f"total_{s}_trade_{_UNIT[u]}",
        PROP_MAP[f"prop_{s}_match_{u}"],
        PROP_MAP[f"prop_{s}_deal_{u}"],
    )
    for s in _SIDES
    for u in _UNIT
]

PRICE_REQUIRED = sorted(
    {"trading_date", *PRICE_MAP.values(), *(c for t in PRICE_IDENTITIES for c in t)}
)
PROP_REQUIRED = sorted(
    {"trading_date", *PROP_MAP.values(), *(c for t in PROP_IDENTITIES for c in t)}
)


# Trường JSON gốc của Vietcap IQ → tên cột snake_case cũ (D147). vd fr_buy_volume_deal ← foreignBuyVolumeDeal,
# total_deal_buy_trade_volume ← totalDealBuyTradeVolume. Đối chiếu với flow_daily cũ (vnstock_data) khi triển khai.
_CAMEL_UNIT = {"volume": "Volume", "value": "Value"}
_CAMEL_FR_KIND = {"matched": "Matched", "deal": "Deal", "total": "Total"}
PRICE_RAW: dict[str, str] = {
    "trading_date": "tradingDate",
    "matched_volume": "totalMatchVolume",
    "matched_value": "totalMatchValue",
    "deal_volume": "totalDealVolume",
    "deal_value": "totalDealValue",
    "total_volume": "totalVolume",
    "total_value": "totalValue",
    **{
        f"fr_{s}_{u}_{k}": f"foreign{s.capitalize()}{_CAMEL_UNIT[u]}{_CAMEL_FR_KIND[k]}"
        for s in _SIDES
        for u in _CAMEL_UNIT
        for k in _CAMEL_FR_KIND
    },
    "fr_total_room": "foreignTotalRoom",
    "fr_current_room": "foreignCurrentRoom",
    "fr_owned_percentage": "foreignOwnedPercentage",
}
PROP_RAW: dict[str, str] = {
    "trading_date": "tradingDate",
    **{
        f"total_{k}_{s}_trade_{u}": f"total{k.capitalize()}{s.capitalize()}Trade{_CAMEL_UNIT[u]}"
        for k in ("match", "deal")
        for s in ("buy", "sell")
        for u in _CAMEL_UNIT
    },
    **{
        f"total_{k}_trade_net_{u}": f"total{k.capitalize()}TradeNet{_CAMEL_UNIT[u]}"
        for k in ("match", "deal")
        for u in _CAMEL_UNIT
    },
    **{
        f"total_{s}_trade_{u}": f"total{s.capitalize()}Trade{_CAMEL_UNIT[u]}"
        for s in ("buy", "sell")
        for u in _CAMEL_UNIT
    },
    **{f"total_trade_net_{u}": f"totalTradeNet{_CAMEL_UNIT[u]}" for u in _CAMEL_UNIT},
}

class FlowSchemaError(ValueError):
    """Nguồn đổi schema (thiếu cột / trùng ngày): dừng cả job, không chạy tiếp."""


class FlowRateLimited(RuntimeError):
    """Nguồn báo vượt hạn mức (HTTP 429/418): job chờ rồi thử lại chính mã đó (D93), hết lượt thì dừng."""


class FlowConfigError(RuntimeError):
    """Cấu hình flow_ingest sai (nguồn chưa hỗ trợ, domain ngoài allowlist): dừng cả job."""


def validate_tickers(tickers: Iterable[str], universe: set[str]) -> list[str]:
    """Chỉ nhận mã đúng regex và thuộc VN100 (chống injection)."""
    out: list[str] = []
    for raw in tickers:
        ticker = str(raw).strip().upper()
        if not TICKER_RE.fullmatch(ticker):
            raise ValueError(f"Mã không hợp lệ: {raw!r}")
        if ticker not in universe:
            raise ValueError(f"Mã ngoài VN100: {ticker}")
        out.append(ticker)
    return out


def _require(df: pd.DataFrame, required: list[str], what: str) -> None:
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise FlowSchemaError(f"VCI {what} thiếu cột: {', '.join(missing)}")
    if df["trading_date"].isna().any() or df["trading_date"].duplicated().any():
        raise FlowSchemaError(f"VCI {what} có trading_date rỗng/trùng")


def _part(
    df: pd.DataFrame,
    required: list[str],
    mapping: dict[str, str],
    triples: list[tuple[str, str, str]],
    what: str,
    rel_tol: float,
) -> tuple[pd.DataFrame, dict[dt.date, list[str]]]:
    """Map cột + cờ 'id:<cột tổng>' khi |tổng − (khớp + thỏa thuận)| > tol × max(|·|, 1)."""
    _require(df, required, what)
    dates = pd.to_datetime(df["trading_date"]).dt.date.tolist()
    num = {
        c: pd.to_numeric(df[c]).to_numpy()
        for c in {*mapping.values(), *(c for t in triples for c in t)}
    }
    part = pd.DataFrame(
        {dst: num[src] for dst, src in mapping.items()},
        index=pd.Index(dates, name="trade_date"),
    )
    prefix = "prop:" if what == "prop_trade" else ""
    flags: dict[dt.date, list[str]] = {d: [] for d in dates}
    for total, match, deal in triples:
        t, m, d_ = num[total], num[match], num[deal]
        scale = np.maximum.reduce([np.abs(t), np.abs(m), np.abs(d_), np.ones_like(t)])
        bad = (
            np.abs(t - (m + d_)) > rel_tol * scale
        )  # NaN so sánh ra False: không gắn cờ, giữ NaN
        for date, is_bad in zip(dates, bad):
            if is_bad:
                flags[date].append(f"id:{prefix}{total}")
    return part, flags


def to_flow_frame(
    ticker: str,
    price: pd.DataFrame | None,
    prop: pd.DataFrame | None,
    rel_tol: float,
    source: str = "VCI",
) -> pd.DataFrame:
    """Ghép price_history + prop_trade về cột flow_daily (chưa có fetched_at/is_final/batch_id)."""
    cols = ["ticker", "trade_date", "source", *MEASURE_COLUMNS, "quality_flags"]
    pieces = {
        missing: _part(df, req, mapping, triples, what, rel_tol)
        for df, req, mapping, triples, what, missing in (
            (
                price,
                PRICE_REQUIRED,
                PRICE_MAP,
                PRICE_IDENTITIES,
                "price_history",
                "no_price",
            ),
            (prop, PROP_REQUIRED, PROP_MAP, PROP_IDENTITIES, "prop_trade", "no_prop"),
        )
        if df is not None and not df.empty
    }
    if not pieces:
        return pd.DataFrame(columns=cols)
    merged = (
        pd.concat([part for part, _ in pieces.values()], axis=1)
        .sort_index()
        .rename_axis("trade_date")
    )
    out = merged.reindex(columns=list(MEASURE_COLUMNS)).reset_index()
    flags: list[str | None] = []
    for date in merged.index:
        codes: list[str] = []
        for missing in ("no_price", "no_prop"):
            got = pieces[missing][1] if missing in pieces else {}
            codes += got.get(date, [missing])  # thiếu cả nhóm → NULL, không phải 0
        flags.append(",".join(sorted(codes)) or None)
    out["quality_flags"] = flags
    out["ticker"] = ticker
    out["source"] = source
    return out[cols]


class FlowClient:
    """Gọi thẳng API VCI (D147) có throttle theo flow_ingest.max_calls_per_minute; mỗi mã 2 lượt gọi
    (thêm lượt khi một khoảng ngày dài hơn một trang)."""

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        defaults = load_defaults()
        self.cfg = cfg or defaults["flow_ingest"]
        # cùng quy ước đẳng thức dòng tiền với tab (money_flow.net_identity_rel_tol)
        self.rel_tol = float(defaults["money_flow"]["net_identity_rel_tol"])
        self._gap = 60.0 / float(self.cfg["max_calls_per_minute"])
        self._sleep, self._clock, self._opener = sleep, clock, opener
        self._last: float | None = None

    def _url(self, key: str, ticker: str) -> str:
        if self.cfg["source"] != "VCI":
            raise FlowConfigError(f"flow_ingest.source chưa hỗ trợ: {self.cfg['source']}")
        url = str(self.cfg["api"][key]).format(ticker=ticker)
        host = urlparse(url).hostname
        if host not in self.cfg["allowed_domains"]:
            raise FlowConfigError(f"Domain VCI ngoài allowlist flow_ingest: {host}")
        return url

    def _call(self, fn: Callable[..., Any], **kwargs: Any) -> Any:
        if self._last is not None:
            wait = self._gap - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        try:
            return fn(**kwargs)
        finally:
            self._last = self._clock()

    def _get_json(self, url: str) -> Any:
        api = self.cfg["api"]
        req = urllib.request.Request(url, headers=dict(api["headers"]))
        try:
            with self._opener(req, timeout=float(api["timeout_sec"])) as r:
                return json.load(r)
        except urllib.error.HTTPError as exc:
            if exc.code in api["rate_limit_status"]:
                raise FlowRateLimited(f"VCI trả HTTP {exc.code} (vượt hạn mức)") from None
            raise

    def _history(
        self, key: str, raw: dict[str, str], ticker: str, start: dt.date, end: dt.date
    ) -> pd.DataFrame | None:
        """Mọi trang của một khoảng ngày → khung cột snake_case; không có dòng nào → None."""
        api, base = self.cfg["api"], self._url(key, ticker)
        rows: list[dict[str, Any]] = []
        for page in range(int(api["max_pages"])):
            q = urllib.parse.urlencode(
                {
                    "timeFrame": "ONE_DAY",
                    "fromDate": f"{start:%Y%m%d}",
                    "toDate": f"{end:%Y%m%d}",
                    "page": page,
                    "size": int(api["page_size"]),
                }
            )
            body = self._call(self._get_json, url=f"{base}?{q}")
            data = body.get("data") if isinstance(body, dict) else None
            content = data.get("content") if isinstance(data, dict) else None
            if not isinstance(content, list):
                raise FlowSchemaError(f"VCI {key} trả JSON không có data.content")
            rows += content
            if not content or data.get("last", True):
                break
        else:
            raise FlowSchemaError(f"VCI {key} {ticker}: quá {api['max_pages']} trang")
        if not rows:
            return None
        frame = pd.DataFrame(rows)
        return frame.rename(columns={src: dst for dst, src in raw.items()})

    def fetch(self, ticker: str, start: dt.date, end: dt.date) -> pd.DataFrame:
        if not TICKER_RE.fullmatch(ticker):
            raise ValueError(f"Mã không hợp lệ: {ticker!r}")
        price = self._history("price_url", PRICE_RAW, ticker, start, end)
        prop = self._history("prop_url", PROP_RAW, ticker, start, end)
        return to_flow_frame(ticker, price, prop, self.rel_tol, self.cfg["source"])
