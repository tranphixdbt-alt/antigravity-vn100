"""Công cụ chỉ đọc thêm cho góc chat AI của web hợp nhất (lát 7, D120).

Học cách TCBS MCP chia công cụ theo nhóm (thị trường, mã, kỹ thuật, cùng ngành; mục 15 của
docs/PLAN_WEB_HOP_NHAT.md) nhưng tính hoàn toàn từ dữ liệu của dự án, không gọi TCBS. Các công cụ này chỉ nằm
trong bộ công cụ của web (`WEB_TOOLS`); bot Discord vẫn dùng đúng `assistant.TOOLS` như cũ.

Phạm vi là rổ VN100 (dữ liệu giá của dự án chỉ có VN100 và VN-Index), không phải toàn sàn:
- độ rộng: số mã VN100 tăng, giảm, đứng giá mỗi phiên so với phiên trước;
- mã dẫn dắt: đóng góp của từng mã vào biến động của rổ VN100 tính theo vốn hóa, ước tính
  đóng góp_i = w_i × r_i × 100 (điểm phần trăm), w_i = vốn hóa đầu kỳ của mã ÷ tổng vốn hóa đầu kỳ của rổ,
  r_i = giá cuối kỳ ÷ giá đầu kỳ − 1; tổng các đóng góp bằng mức thay đổi của rổ theo vốn hóa. Không phải điểm VN-Index
  (VN-Index gồm cả các mã ngoài VN100);
- kỹ thuật: giá so với các đường trung bình giản đơn, RSI14 và MACD(12, 26, 9) đúng công thức của
  `technical_chart.add_technical_indicators`; chỉ mô tả, không gắn nhãn mua bán;
- cùng ngành: các chỉ số của đợt xếp hạng VN100 gần nhất cho các mã cùng ngành.
"""

from __future__ import annotations

import re
from math import isfinite
from typing import Any

import pandas as pd

from valuation.services import assistant

SMA_WINDOWS = (
    5,
    10,
    20,
    50,
    100,
    200,
)  # các đường trung bình giản đơn hay dùng (TCBS cũng dùng bộ này)
WEEKS_52 = 250  # số phiên giao dịch trong khoảng một năm


def _num(v: Any, digits: int = 2) -> float | None:
    return assistant._clean(v, digits)


# ---------- thị trường hôm nay ----------


def tool_market_today() -> dict:
    """Bản tóm tắt tab Hôm nay của web (cùng hàm web_market.market), rút gọn cho AI."""
    from valuation.db.session import SessionLocalRead
    from valuation.services import web_market

    db = SessionLocalRead()
    try:
        m = web_market.market(db)
    finally:
        db.close()
    cs = m.get("chi_so") or {}
    return {
        "nhan_thi_truong": m.get("nhan"),
        "tieu_de": m.get("tieu_de"),
        "gia_den": m.get("gia_den"),
        "du_lieu_cu": m.get("cu"),
        "vn_index": {
            "diem": cs.get("diem"),
            "thay_doi": cs.get("thay_doi"),
            "xu_huong": cs.get("xu_huong"),
            "rsi14": cs.get("rsi"),
            "khang_cu": cs.get("khang_cu"),
            "ho_tro": cs.get("ho_tro"),
        },
        "bon_tru_cot": [
            {"ten": p["ten"], "diem": p["diem"], "tom_tat": p["tom_tat"]}
            for p in m.get("tru_cot") or []
        ],
        "so_phien": m.get("so_phien"),
        "nganh_manh": m.get("nganh_manh"),
        "nganh_yeu": m.get("nganh_yeu"),
        "ma_co_luc": m.get("ma_co_luc"),
        "ghi_chu": "diem trụ cột: 1 thuận, 0 trung tính, -1 bất lợi. Ngành và mã tính trên rổ VN100.",
    }


# ---------- độ rộng ----------


def breadth_counts(closes: pd.DataFrame, sessions: int) -> list[dict]:
    """Số mã tăng, giảm, đứng giá ở mỗi phiên trong `sessions` phiên cuối (so với phiên liền trước).

    `closes`: bảng giá đóng cửa, chỉ mục là ngày (tăng dần), mỗi cột một mã. Mã thiếu giá một trong hai phiên thì
    không tính ở phiên đó.
    """
    if closes.shape[0] < 2:
        return []
    diff = closes.diff().iloc[1:]
    out = []
    for day, row in diff.tail(sessions).iterrows():
        row = row.dropna()
        out.append(
            {
                "ngay": pd.Timestamp(day).date().isoformat(),
                "tang": int((row > 0).sum()),
                "giam": int((row < 0).sum()),
                "dung": int((row == 0).sum()),
            }
        )
    return out


def _vn100_closes() -> pd.DataFrame:
    from valuation.config import load_defaults
    from valuation.db.session import SessionLocalRead
    from valuation.views import market_overview as mo

    db = SessionLocalRead()
    try:
        _, closes, _, _ = mo.load_market_data(db, load_defaults()["market_overview"])
    finally:
        db.close()
    return closes


def tool_breadth(sessions: int) -> dict:
    days = breadth_counts(_vn100_closes(), sessions)
    tang = sum(d["tang"] for d in days)
    tong = sum(d["tang"] + d["giam"] + d["dung"] for d in days)
    return {
        "pham_vi": "rổ VN100, không phải toàn sàn",
        "so_phien": len(days),
        "phien": days,
        "phien_tang_nhieu_hon_giam": sum(1 for d in days if d["tang"] > d["giam"]),
        "ty_le_luot_tang_pct": _num(tang / tong * 100, 1) if tong else None,
    }


# ---------- mã dẫn dắt ----------


def contributions(
    first: pd.Series, last: pd.Series, shares: dict[str, float]
) -> pd.DataFrame:
    """Đóng góp của từng mã vào biến động của rổ theo vốn hóa (điểm phần trăm), xem docstring của mô-đun.

    `first`, `last`: giá đầu và cuối kỳ theo mã; `shares`: số cổ phiếu lưu hành (cùng gốc với giá đã điều chỉnh).
    Mã thiếu giá hay thiếu số cổ phiếu bị bỏ, và không tính vào tổng vốn hóa.
    """
    rows = []
    for t in first.index:
        p0, p1, n = first.get(t), last.get(t), shares.get(t)
        if p0 is None or p1 is None or not n or not (p0 > 0) or not isfinite(float(p1)):
            continue
        rows.append(
            {
                "ma": t,
                "von_hoa_dau": float(p0) * float(n),
                "ty_suat": float(p1) / float(p0) - 1.0,
            }
        )
    df = pd.DataFrame(rows, columns=["ma", "von_hoa_dau", "ty_suat"])
    if df.empty:
        return df.assign(ty_trong=[], dong_gop=[])
    df["ty_trong"] = df["von_hoa_dau"] / df["von_hoa_dau"].sum()
    df["dong_gop"] = df["ty_trong"] * df["ty_suat"] * 100.0
    return df.sort_values("dong_gop", ascending=False).reset_index(drop=True)


def _shares(tickers: list[str]) -> dict[str, float]:
    from valuation.data_access.repo import get_shares_outstanding_repo
    from valuation.db.session import SessionLocalRead

    db = SessionLocalRead()
    out: dict[str, float] = {}
    try:
        for t in tickers:
            try:
                out[t] = get_shares_outstanding_repo(db, t)
            except ValueError:
                continue  # mã không có số cổ phiếu hợp lệ: bỏ khỏi phép tính, ghi số mã đã dùng ở kết quả
    finally:
        db.close()
    return out


def tool_index_movers(sessions: int, top: int) -> dict:
    closes = _vn100_closes()
    if closes.shape[0] <= sessions:
        return {"error": f"Chưa đủ {sessions + 1} phiên giá để tính"}
    window = closes.iloc[-1 - sessions :]
    first, last = window.iloc[0], window.iloc[-1]
    df = contributions(first, last, _shares(list(closes.columns)))
    rows = lambda d: [
        {
            "ma": r.ma,
            "dong_gop_diem_pct": _num(r.dong_gop, 2),
            "ty_suat_pct": _num(r.ty_suat * 100, 1),
        }
        for r in d.itertuples()
    ]
    return {
        "pham_vi": "rổ VN100 tính theo vốn hóa (số cổ phiếu lưu hành × giá), ước tính; không phải điểm VN-Index",
        "tu_ngay": pd.Timestamp(window.index[0]).date().isoformat(),
        "den_ngay": pd.Timestamp(window.index[-1]).date().isoformat(),
        "so_ma_tinh": len(df),
        "ro_thay_doi_pct": _num(df["dong_gop"].sum(), 2) if len(df) else None,
        "keo_len": rows(df.head(top)),
        "keo_xuong": rows(df.sort_values("dong_gop").head(top)),
    }


# ---------- kỹ thuật ----------


def tech_summary(close: pd.Series) -> dict:
    """Giá so với các đường trung bình, RSI14, MACD; chỉ mô tả trạng thái, không phải tín hiệu mua bán."""
    from valuation.analysis.technical_chart import add_technical_indicators

    close = close.dropna().astype(float)
    if close.empty:
        return {"error": "Không có giá"}
    last = float(close.iloc[-1])
    above, values = {}, {}
    for w in SMA_WINDOWS:
        if len(close) >= w:
            sma = float(close.tail(w).mean())
            values[str(w)] = _num(sma, 0)
            above[str(w)] = last > sma
    ind = add_technical_indicators(
        pd.DataFrame({"close": close, "high": close, "low": close})
    ).iloc[-1]
    year = close.tail(WEEKS_52)
    hi, lo = float(year.max()), float(year.min())
    return {
        "gia": _num(last, 0),
        "duong_trung_binh": values,
        "gia_tren_duong": above,
        "so_duong_gia_dang_tren": sum(above.values()),
        "so_duong_tinh_duoc": len(above),
        "rsi14": _num(ind.get("RSI14"), 1),
        "macd": _num(ind.get("MACD"), 2),
        "macd_tin_hieu": _num(ind.get("MACD_SIGNAL"), 2),
        "macd_tren_tin_hieu": (
            None
            if pd.isna(ind.get("MACD")) or pd.isna(ind.get("MACD_SIGNAL"))
            else bool(ind["MACD"] > ind["MACD_SIGNAL"])
        ),
        "dinh_1_nam": _num(hi, 0),
        "day_1_nam": _num(lo, 0),
        "cach_dinh_pct": _num((last / hi - 1) * 100, 1) if hi else None,
        "cach_day_pct": _num((last / lo - 1) * 100, 1) if lo else None,
        "so_phien_du_lieu": len(close),
    }


def tool_technical(ticker: str) -> dict:
    from valuation.db.models import PricesDaily
    from valuation.db.session import SessionLocalRead

    db = SessionLocalRead()
    try:
        rows = (
            db.query(PricesDaily.trade_date, PricesDaily.close)
            .filter(PricesDaily.ticker == ticker, PricesDaily.close.isnot(None))
            .order_by(PricesDaily.trade_date.desc())
            .limit(WEEKS_52 + 50)
            .all()
        )
    finally:
        db.close()
    if not rows:
        return {"ticker": ticker, "error": "Không có giá"}
    s = pd.Series({d: float(c) for d, c in rows}).sort_index()
    return {
        "ticker": ticker,
        "ngay": pd.Timestamp(s.index[-1]).date().isoformat(),
        **tech_summary(s),
        "ghi_chu": "Mô tả trạng thái kỹ thuật, không phải tín hiệu mua bán.",
    }


# ---------- cùng ngành ----------


def peer_table(rows: list[dict], ticker: str) -> dict:
    """Các mã cùng ngành với `ticker` trong đợt xếp hạng, và hạng của mã đó theo ROE, tăng trưởng doanh thu (1 = cao nhất).

    Mã có `blockers` (chưa qua cổng công bố) thì không đưa giá trị hợp lý và upside.
    """
    own = next((r for r in rows if r.get("ticker") == ticker), None)
    if own is None:
        return {"error": f"{ticker} không có trong đợt xếp hạng"}
    peers = [
        r for r in rows if r.get("sector") == own.get("sector") and not r.get("error")
    ]

    def row(r: dict) -> dict:
        m, prof = r.get("metrics") or {}, r.get("profiles") or {}
        mo = not r.get("blockers")
        return {
            "ma": r.get("ticker"),
            "ten": r.get("name"),
            "roe_pct": (
                _num((m.get("roe") or 0) * 100, 1) if m.get("roe") is not None else None
            ),
            "tang_truong_doanh_thu_pct": (
                _num(m["revenue_cagr"] * 100, 1)
                if m.get("revenue_cagr") is not None
                else None
            ),
            "no_xau_pct": _num(m["npl"] * 100, 2) if m.get("npl") is not None else None,
            "diem_phong_thu": _num((prof.get("defensive") or {}).get("score"), 1),
            "diem_tich_san": _num((prof.get("accumulation") or {}).get("score"), 1),
            "upside_pct": _num(r.get("upside_pct"), 1) if mo else None,
        }

    table = [row(r) for r in peers]
    # cột trống ở mọi mã trong ngành (vd nợ xấu ngoài ngân hàng) thì bỏ, để AI không nhắc tới chỉ số không áp dụng;
    # upside giữ lại vì trống ở đây nghĩa là chưa công bố
    empty = {
        k
        for k in table[0]
        if k not in ("ma", "ten", "upside_pct") and all(x[k] is None for x in table)
    }
    table = [{k: v for k, v in x.items() if k not in empty} for x in table]

    def rank(key: str) -> int | None:
        vals = [x.get(key) for x in table if x.get(key) is not None]
        mine = next(x.get(key) for x in table if x["ma"] == ticker)
        return None if mine is None else 1 + sum(1 for v in vals if v > mine)

    return {
        "ma": ticker,
        "nganh": own.get("sector"),
        "so_ma_cung_nganh": len(table),
        "hang_roe": rank("roe_pct"),
        "hang_tang_truong_doanh_thu": rank("tang_truong_doanh_thu_pct"),
        "cac_ma": table,
        "ghi_chu": "Hạng 1 = cao nhất trong ngành. upside trống khi mã chưa qua cổng công bố.",
    }


def tool_peers(ticker: str) -> dict:
    from valuation.services.ranking_store import latest_snapshot

    snap = latest_snapshot() or {}
    if not snap.get("rows"):
        return {"error": "Chưa có đợt xếp hạng VN100 nào"}
    out = peer_table(list(snap["rows"]), ticker)
    out["dot_xep_hang"] = snap.get("run_id")
    return out


# ---------- khối ngoại ----------

TY = 1e9  # cột khối ngoại trong prices_daily tính bằng đồng; công cụ trả tỷ đồng


def _foreign_frame(days_back: int) -> pd.DataFrame:
    """Khối ngoại của rổ VN100 (đồng), mỗi dòng một mã một phiên có giá. NaN = phiên đó nguồn không có khối ngoại."""
    from datetime import timedelta

    from valuation.db.models import PricesDaily, Ticker
    from valuation.db.session import SessionLocalRead

    since = assistant._today() - timedelta(days=days_back)
    db = SessionLocalRead()
    try:
        q = (
            db.query(
                PricesDaily.ticker,
                PricesDaily.trade_date,
                PricesDaily.foreign_buy_val,
                PricesDaily.foreign_sell_val,
                PricesDaily.foreign_net_val,
                PricesDaily.foreign_net_vol,
            )
            .join(Ticker, Ticker.ticker == PricesDaily.ticker)
            .filter(
                Ticker.is_vn100,
                PricesDaily.trade_date >= since,
                PricesDaily.close.isnot(None),
            )
        )
        df = pd.DataFrame(
            q.all(), columns=["ma", "ngay", "mua", "ban", "rong", "rong_kl"]
        )
    finally:
        db.close()
    for c in ("mua", "ban", "rong", "rong_kl"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _last_days(df: pd.DataFrame, sessions: int) -> list:
    return sorted(df["ngay"].unique())[-sessions:]


def foreign_ticker_table(df: pd.DataFrame, ticker: str, sessions: int) -> dict:
    """Khối ngoại từng phiên của một mã trong `sessions` phiên giao dịch gần nhất của rổ (tỷ đồng).

    Phiên mã có giá mà không có số khối ngoại thì ghi `thieu`, không tính vào tổng.
    """
    days = _last_days(df, sessions)
    own = df[(df["ma"] == ticker) & df["ngay"].isin(days)].set_index("ngay")
    rows, missing = [], []
    for d in days:
        r = own.loc[d] if d in own.index else None
        if r is None or pd.isna(r["rong"]):
            missing.append(pd.Timestamp(d).date().isoformat())
            continue
        rows.append(
            {
                "ngay": pd.Timestamp(d).date().isoformat(),
                "mua_ty": _num(r["mua"] / TY),
                "ban_ty": _num(r["ban"] / TY),
                "rong_ty": _num(r["rong"] / TY),
                "rong_cp": _num(r["rong_kl"], 0),
            }
        )
    net = own.loc[own.index.isin(days), "rong"].sum(min_count=1) / TY
    return {
        "ma": ticker,
        "don_vi": "tỷ đồng; gồm khớp lệnh và thỏa thuận",
        "so_phien": len(days),
        "phien": rows,
        "phien_thieu": missing,
        "tong_rong_ty": _num(net),
        "phien_mua_rong": sum(1 for x in rows if (x["rong_ty"] or 0) > 0),
        "phien_ban_rong": sum(1 for x in rows if (x["rong_ty"] or 0) < 0),
    }


def foreign_rank(df: pd.DataFrame, sessions: int, top: int) -> dict:
    """Mã VN100 khối ngoại mua ròng, bán ròng nhiều nhất cộng dồn `sessions` phiên (tỷ đồng)."""
    days = _last_days(df, sessions)
    w = df[df["ngay"].isin(days)]
    have = w.groupby("ngay")["rong"].apply(lambda s: s.notna().mean())
    missing = [
        pd.Timestamp(d).date().isoformat() for d, share in have.items() if share < 0.5
    ]
    net = w.groupby("ma")["rong"].sum(min_count=1).dropna() / TY
    row = lambda s: [{"ma": m, "rong_ty": _num(v)} for m, v in s.items()]
    return {
        "pham_vi": "rổ VN100, không phải toàn sàn; gồm khớp lệnh và thỏa thuận",
        "tu_ngay": pd.Timestamp(days[0]).date().isoformat() if days else None,
        "den_ngay": pd.Timestamp(days[-1]).date().isoformat() if days else None,
        "so_phien": len(days),
        "phien_thieu_khoi_ngoai": missing,
        "ro_rong_ty": _num(net.sum()) if len(net) else None,
        "mua_rong_nhieu_nhat": row(net[net > 0].sort_values(ascending=False).head(top)),
        "ban_rong_nhieu_nhat": row(net[net < 0].sort_values().head(top)),
    }


def tool_foreign_flow(ticker: str, sessions: int) -> dict:
    return foreign_ticker_table(
        _foreign_frame(int(sessions * 1.6) + 15), ticker, sessions
    )


def tool_foreign_top(sessions: int, top: int) -> dict:
    return foreign_rank(_foreign_frame(int(sessions * 1.6) + 15), sessions, top)


# ---------- chứng quyền, ETF, hợp đồng tương lai (người dùng 27/11/2026: "cho Ếch đọc hết số liệu") ----------
# Lấy đúng số các tab của web đang hiện, từ dịch vụ chứng quyền (`web_cw.fetch`, repo cw_scanner); không tính lại gì.

CW_GROUPS = {"nen_xem_xet": "NÊN XEM XÉT", "theo_doi": "THEO DÕI", "bo_qua": "BỎ QUA"}
CW_SORTS = {
    "re": ("dat_re", False),
    "don_bay": ("don_bay", True),
    "kl": ("kl", True),
    "hoa_von": ("hoa_von", False),
}
CW_FIELDS = (
    "ma",
    "cs",
    "tcph",
    "con_ngay",
    "gd_cuoi",
    "gia_cs",
    "gia_th",
    "ty_le",
    "gia_mua",
    "hop_ly",
    "dat_re",
    "hoa_von",
    "don_bay",
    "delta",
    "hv",
    "iv",
    "iv_hv",
    "kl",
    "kl_chao_ban",
    "nhom",
    "ly_do",
)
CW_NOTE = (
    "dat_re: % giá mua so với giá hợp lý Black-Scholes theo HV (âm là rẻ hơn); hoa_von: % cổ phiếu cơ sở phải tăng để"
    " hòa vốn tới đáo hạn; hv, iv: %/năm; iv_hv: điểm %; con_ngay: ngày tới đáo hạn; giá đồng. Số lúc quét."
)


def _cw_fetch(path: str) -> Any:
    from valuation.services import web_cw

    try:
        return web_cw.fetch(path)
    except web_cw.CwServiceError as exc:
        return {"error": f"Dịch vụ chứng quyền: {exc.detail}"}


def _pick(row: dict, keys: tuple[str, ...]) -> dict:
    return {k: row.get(k) for k in keys}


def cw_table(
    data: dict,
    underlying: str | None,
    group: str | None,
    sort: str | None,
    top: int,
    fields: tuple[str, ...] = CW_FIELDS,
) -> dict:
    """Lọc, xếp danh sách chứng quyền của lần quét mới nhất. Không có cách xếp: giữ thứ tự của tab (theo nhóm)."""
    if data.get("error") or not data.get("co"):
        return {"error": data.get("error") or "Chưa có lần quét chứng quyền nào"}
    rows = list(data["cw"])
    if underlying:
        rows = [r for r in rows if r.get("cs") == underlying]
    if group:
        rows = [r for r in rows if r.get("nhom") == CW_GROUPS[group]]
    if sort:
        key, desc = CW_SORTS[sort]
        rows = [r for r in rows if r.get(key) is not None]
        rows.sort(key=lambda r: float(r[key]), reverse=desc)
    return {
        "lan_quet": data.get("lan_quet"),
        "quet_cu": data.get("cu"),
        "tong_so_cw": data.get("tong"),
        "so_theo_nhom": {g["ten"]: g["so"] for g in data.get("nhom", [])},
        "tieu_chi_nhom": "Nên xem xét = đạt cả 4 tiêu chí (ngày còn lại, IV − HV, % hòa vốn, khối lượng); Theo dõi = trượt 1",
        "nguong": data.get("nguong"),
        "so_dong_khop_loc": len(rows),
        "cw": [_pick(r, fields) for r in rows[:top]],
        "ghi_chu": CW_NOTE,
    }


def tool_cw_list(
    underlying: str | None, group: str | None, sort: str | None, top: int
) -> dict:
    return cw_table(_cw_fetch("/api/chung-quyen"), underlying, group, sort, top)


def tool_cw_detail(code: str) -> dict:
    d = _cw_fetch(f"/api/chung-quyen/{code}")
    if d.get("error"):
        return d
    return {
        "lan_quet": d.get("lan_quet"),
        "cw": _pick(d["cw"], CW_FIELDS),
        "tieu_chi": d.get("tieu_chi"),
        "ngay_dao_han": d.get("ngay_dao_han"),
        "lai_suat_phi_rui_ro_pct": d.get("r"),
        "cung_co_phieu_co_so": [
            _pick(
                r,
                (
                    "ma",
                    "tcph",
                    "con_ngay",
                    "gia_mua",
                    "dat_re",
                    "iv_hv",
                    "hoa_von",
                    "nhom",
                ),
            )
            for r in d.get("cung_cs", [])[:12]
        ],
        "ghi_chu": CW_NOTE,
    }


ETF_FIELDS = (
    "Mã",
    "Chỉ số",
    "Đạt",
    "Giá chào bán",
    "KL chào bán",
    "iNAV",
    "Chiết khấu mua được %",
    "Lãi ròng nếu về NAV %",
    "Mua được đạt ngưỡng (đ)",
    "CL NAV trung vị 20P %",
    "CL NAV trung vị 1N %",
    "GTGD TB20 (tỷ)",
    "Phí quản lý %",
    "Cảnh báo",
)


def etf_table(data: dict, code: str | None, top: int) -> dict:
    if data.get("error") or not data.get("co"):
        return {"error": data.get("error") or "Chưa có kết quả ETF"}
    rows = data["chiet_khau"]["dong"]  # đã xếp theo lãi ròng nếu về NAV, cao trước
    if code:
        rows = [r for r in rows if r.get("Mã") == code]
        if not rows:
            return {"error": f"Không có quỹ {code} trong bảng ETF"}
    return {
        "luc": data.get("luc"),
        "so_quy": data.get("so_quy"),
        "nguong": data.get("nguong"),
        "so_quy_dat_nguong": sum(1 for r in data["chiet_khau"]["dong"] if r.get("Đạt")),
        "quy": [_pick(r, ETF_FIELDS) for r in rows[:top]],
        "chi_so": [
            _pick(
                r,
                (
                    "Mã",
                    "Giá",
                    "1T %",
                    "3T %",
                    "1N %",
                    "Xu hướng",
                    "RSI14",
                    "Cách đỉnh 1N %",
                ),
            )
            for r in data["chi_so"]["dong"]
        ],
        "ghi_chu": "Chiết khấu dương: mua được dưới iNAV. Đạt: lãi ròng nếu về NAV ≥ ngưỡng và mua được ≥ mức tối thiểu. CL = chênh lệch giá so với NAV.",
    }


def tool_etf(code: str | None, top: int) -> dict:
    return etf_table(_cw_fetch("/api/etf"), code, top)


def tool_futures() -> dict:
    d = _cw_fetch("/api/phai-sinh")
    if d.get("error"):
        return d
    keys = (
        "ma",
        "thang",
        "gia",
        "ngay_gia",
        "kl",
        "gd_cuoi",
        "con_ngay",
        "so_phien",
        "basis",
        "basis_pt",
        "nam_hoa",
        "ky_quy",
    )
    return {
        "luc": d.get("luc"),
        "he_so_nhan": d.get("he_so_nhan"),
        "lai_suat_phi_rui_ro_pct": d.get("r"),
        "chi_so": [
            {
                "chi_so": n["chi_so"],
                "diem": n["diem"],
                "ngay": n["ngay"],
                "ty_le_ky_quy_pct": n["ty_le_ky_quy"],
                "hop_dong": [_pick(h, keys) for h in n["hop_dong"]],
            }
            for n in d.get("nhom", [])
        ],
        "canh_bao": d.get("canh_bao"),
        "ghi_chu": "basis = giá hợp đồng − điểm chỉ số (điểm); basis_pt, nam_hoa: %; ky_quy: đồng ký quỹ ban đầu mỗi hợp đồng.",
    }


def tool_alerts() -> dict:
    """Cảnh báo bất thường đang mua được, cùng số với chuông Cảnh báo của web."""
    from valuation.services import web_alerts, web_cw

    try:
        c = web_alerts._shared(False)
    except web_cw.CwServiceError as exc:
        return {"error": f"Dịch vụ chứng quyền: {exc.detail}"}
    hd = (
        "bi_danh",
        "chi_so",
        "gia",
        "basis",
        "hop_ly",
        "lech",
        "lai_khoa",
        "tin_hieu",
        "ly_do",
    )
    return {
        "luc": c.get("luc"),
        "ngoai_gio": c.get("ngoai_gio"),
        "nguong": c.get("nguong"),
        "cw_re_bat_thuong": (c.get("cw") or [])[:10],
        "cw_giam_manh_hom_nay": (c.get("giam_manh") or [])[:10],
        "etf_bat_thuong": (c.get("etf") or [])[:10],
        "hop_dong_tuong_lai": [_pick(h, hd) for h in c.get("hd") or []],
        "loi": c.get("loi") or [],
    }


WEB_TOOLS: dict = {
    **assistant.TOOLS,
    "market_today": (
        tool_market_today,
        "Thị trường hôm nay: nhãn thị trường, bốn trụ cột, VN-Index (xu hướng, kháng cự, hỗ trợ), ngành mạnh yếu, mã có lực.",
        "{}",
    ),
    "breadth": (
        tool_breadth,
        "Độ rộng thị trường: số mã VN100 tăng, giảm, đứng giá mỗi phiên trong N phiên gần nhất.",
        '{"sessions": 10}',
    ),
    "index_movers": (
        tool_index_movers,
        "Mã kéo rổ VN100 lên và xuống nhiều nhất trong N phiên (ước tính theo vốn hóa).",
        '{"sessions": 20, "top": 5}',
    ),
    "technical": (
        tool_technical,
        "Trạng thái kỹ thuật của 1 mã: giá so với đường trung bình 5-200 phiên, RSI14, MACD, đỉnh đáy 1 năm.",
        '{"ticker": "HPG"}',
    ),
    "foreign_flow": (
        tool_foreign_flow,
        "Khối ngoại mua, bán, ròng từng phiên của 1 mã VN100 trong N phiên gần nhất (tỷ đồng), tổng ròng.",
        '{"ticker": "FPT", "sessions": 10}',
    ),
    "foreign_top": (
        tool_foreign_top,
        "Mã VN100 khối ngoại mua ròng, bán ròng nhiều nhất cộng dồn N phiên, và tổng ròng cả rổ.",
        '{"sessions": 5, "top": 5}',
    ),
    "cw_list": (
        tool_cw_list,
        "Chứng quyền của lần quét mới nhất: lọc theo mã cơ sở, nhóm (nen_xem_xet, theo_doi, bo_qua), xếp theo re (rẻ nhất so với giá hợp lý), don_bay, kl, hoa_von; số theo nhóm.",
        '{"underlying": "VRE"|null, "group": "nen_xem_xet"|null, "sort": "re"|null, "top": 10}',
    ),
    "cw_detail": (
        tool_cw_detail,
        "Một chứng quyền: giá, giá hợp lý, đắt rẻ, IV, HV, đòn bẩy, hòa vốn, 4 tiêu chí, ngày đáo hạn, các chứng quyền cùng mã cơ sở.",
        '{"code": "CVRE2609"}',
    ),
    "etf": (
        tool_etf,
        "Quỹ ETF: chiết khấu so với iNAV, lãi ròng nếu về NAV, quỹ đạt ngưỡng mua dưới NAV, biến động các chỉ số; code để xem 1 quỹ.",
        '{"code": "FUEVFVND"|null, "top": 10}',
    ),
    "futures": (
        tool_futures,
        "Hợp đồng tương lai VN30, VN100: giá, basis, basis năm hóa, ngày đáo hạn, ký quỹ.",
        "{}",
    ),
    "alerts": (
        tool_alerts,
        "Cảnh báo hôm nay: chứng quyền rẻ bất thường, chứng quyền giảm mạnh, ETF bất thường, hợp đồng tương lai lệch giá hợp lý.",
        "{}",
    ),
    "peers": (
        tool_peers,
        "So 1 mã với các mã cùng ngành: ROE, tăng trưởng doanh thu, điểm phòng thủ và tích sản, upside.",
        '{"ticker": "VCB"}',
    ),
}


# =====================================================================================================================
# D150 — "trợ lý dữ liệu" (Chủ chốt 03/12/2026, /srv/team kb 2026-12-03-de-xuat-chat-tro-ly-du-lieu mục 6).
# Ếch đọc gần như mọi số web đang hiện, bằng ĐÚNG hàm của trang (chat và trang luôn một bộ số):
# - chứng quyền, ETF bây giờ: đường /bay-gio của D143–D145 (cùng lượt giá 15 giây với bảng và tờ);
# - "Canh thị trường" (D146): đúng bộ lọc của khối trên trang chủ (app.js veCQHomNay) trên cùng nguồn web_alerts._shared;
# - định giá, xếp hạng, vĩ mô, dòng tiền, lịch quyền, cổ tức, tài chính, báo cáo AI: các hàm web_valuation, web_market,
#   web_flow, web_ai_report mà route của trang gọi;
# - danh mục và mức giá cảnh báo CỦA CHÍNH người đang hỏi (`tools_for` buộc sẵn người hỏi; AI không truyền được ai khác).
# Mỗi kết quả kèm "nguon" và "luc_chot" (giờ chốt số) do Python gắn (`stamp`), và câu "tự kiểm trên web" (TU_KIEM).
# =====================================================================================================================

NHAN_HT = {
    "BUY": "MUA",
    "HOLD": "NẮM GIỮ",
    "TRIM": "GIẢM TỶ TRỌNG",
    "SELL": "BÁN",
    "NOT_RATED": "Chưa xếp hạng",
}


def _db_call(fn: Any, *args: Any) -> Any:
    from valuation.db.session import SessionLocalRead

    db = SessionLocalRead()
    try:
        return fn(db, *args)
    finally:
        db.close()


def _scalars(row: dict, drop: tuple[str, ...] = (), digits: int = 4) -> dict:
    """Giữ các trường đơn (số, chữ, đúng/sai) của một dòng; bỏ danh sách, bảng con. Cột giá đồng "(đ)" làm tròn đồng."""
    out = {}
    for k, v in (row or {}).items():
        if k in drop or isinstance(v, (dict, list)):
            continue
        out[k] = _num(v, 0 if "(đ)" in k else digits) if isinstance(v, float) else v
    return out


def _ty(v: Any, digits: int = 1) -> float | None:
    """Đồng → tỷ đồng."""
    try:
        return _num(float(v) / TY, digits)
    except (TypeError, ValueError):
        return None


def _pct(v: Any, digits: int = 1) -> float | None:
    """Phần thập phân → % (0,458 → 45,8)."""
    try:
        return _num(float(v) * 100, digits)
    except (TypeError, ValueError):
        return None


# ---------- định giá, xếp hạng, vĩ mô: cùng hàm với tờ mã, tab Cổ phiếu, khối Vĩ mô ----------


def tool_valuate_web(tickers: list[str]) -> list[dict]:
    """Khối đầu tờ mã (web_valuation.valuation, route /api/co-phieu/{ma}/dinh-gia): giá, giá trị hợp lý, upside, nhãn."""
    from valuation.services import web_valuation

    out = []
    for t in tickers:
        try:
            d = _db_call(web_valuation.valuation, t)
        except Exception as exc:  # noqa: BLE001 — mã lỗi định giá: báo, mã khác vẫn trả
            out.append({"ma": t, "error": f"{type(exc).__name__}: {exc}"[:160]})
            continue
        code = d.get("khuyen_nghi") or ("NOT_RATED" if d.get("chua_xep_hang") else None)
        row: dict = {
            "ma": t,
            "ten": d.get("ten"),
            "gia": _num(d.get("gia"), 0),
            "nhan_he_thong": NHAN_HT.get(code, code),
            "ma_nhan": code,
            "phuong_phap": d.get("phuong_phap_chu"),
            "co_canh_bao": [
                c.get("code") for c in d.get("co") or [] if c.get("level") != "info"
            ],
        }
        if d.get("duoc_cong_bo") and not d.get("chua_xep_hang"):
            fv, gia = d.get("fv"), d.get("gia")
            row.update(
                gia_tri_hop_ly=_num(fv, 0),
                upside_pct=_num(d.get("upside"), 1),
                # cùng một chênh lệch nhìn từ phía giá trị hợp lý: giá thấp (âm: cao) hơn giá trị hợp lý bao nhiêu %
                gia_thap_hon_gia_tri_hop_ly_pct=_num((1 - gia / fv) * 100, 1) if fv and gia and fv > 0 else None,
                fv_noi_tai=_num(d.get("fv_noi_tai"), 0),
                fv_tuong_doi=_num(d.get("fv_tuong_doi"), 0),
            )
        else:
            row["status"] = "Chưa đủ điều kiện công bố giá trị hợp lý (chưa qua cổng kiểm chứng dữ liệu)"
        out.append(row)
    return out


def tool_ranking_web(sector: str | None, top: int, include_excluded: bool) -> dict:
    """Tab Cổ phiếu → Xếp hạng VN100 (web_market.ranking, route /api/xep-hang)."""
    from valuation.services import web_market

    d = _db_call(web_market.ranking)
    if not d.get("co"):
        return {"error": "Chưa có đợt xếp hạng VN100 nào"}
    rows = list(d.get("bang") or [])
    if sector:
        rows = [r for r in rows if sector.lower() in str(r.get("Ngành") or "").lower()]
    if not include_excluded:
        rows = [r for r in rows if not r.get("Ghi chú")]
    return {
        "dot_dinh_gia": d.get("dot"),
        "gia_den": d.get("gia_den"),
        "so_ma": d.get("so_ma"),
        "so_dinh_gia_duoc": d.get("so_dinh_gia"),
        "gia_tri_hop_ly_cu": d.get("cu"),
        "ghi_chu": "Xếp theo upside giảm dần; Hạng = hạng trong cả VN100; Ghi chú khác rỗng = bị loại khỏi danh sách cơ hội.",
        "bang": [_scalars(r, digits=1) for r in rows[:top]],
        "so_dong_khop_loc": len(rows),
        "ung_vien_tich_san": [_scalars(r, digits=1) for r in d.get("tich_san") or []],
        "bo_loc_tich_san": d.get("bo_loc"),
    }


def tool_macro_web() -> dict:
    """Khối Vĩ mô ở tab Hôm nay (web_market.macro, route /api/vi-mo): bảng chỉ số, nhận định nhanh, bản tin đã lưu."""
    from valuation.services import web_market

    d = _db_call(web_market.macro)
    tin = re.sub("[\U0001f1e6-\U0001faff☀-➿️]", "", str(d.get("ban_tin") or ""))
    return {
        "chi_so": [_scalars(r) for r in d.get("chi_so") or []],
        "nhan_dinh_nhanh": d.get("nhan_dinh"),
        "ban_tin_luc": d.get("ban_tin_luc"),
        "ban_tin": tin[:1500],
        "ghi_chu": "cu = true: số đã cũ so với lịch cập nhật của chỉ số đó.",
    }


# ---------- chứng quyền, ETF bây giờ (D143–D145) ----------

CW_FIELDS_NOW = CW_FIELDS + ("gia_khop", "nguon_gia", "lech_20", "moc_lech", "chu_dat_re", "canh_bao")
CW_NOTE_NOW = (
    CW_NOTE.replace(" Số lúc quét.", "")
    + " Số TRỰC TIẾP: định giá lại theo bảng giá lúc 'luc' (cùng lượt với bảng và tờ chứng quyền trên web);"
    " lech_20: % so với thường lệ 20 phiên (mốc moc_lech)."
)


def tool_cw_now(underlying: str | None, group: str | None, sort: str | None, top: int) -> dict:
    d = _cw_fetch("/api/chung-quyen/bay-gio")
    out = cw_table(d, underlying, group, sort, top, CW_FIELDS_NOW)
    if "error" in out:
        return out
    out.update(
        truc_tiep=d.get("truc_tiep"),
        luc=d.get("luc"),
        nguon_gia=d.get("nguon"),
        ghi_chu=CW_NOTE_NOW,
        so_lieu_luc_quet_chi_de_so=d.get("quet"),
    )
    return out


def tool_cw_detail_now(code: str) -> dict:
    d = _cw_fetch(f"/api/chung-quyen/{code}/bay-gio")
    if d.get("error"):
        return d
    return {
        "truc_tiep": d.get("truc_tiep"),
        "luc": d.get("luc"),
        "nguon_gia": d.get("nguon"),
        "cw": _pick(d.get("cw") or {}, CW_FIELDS_NOW),
        "bon_tieu_chi": d.get("tieu_chi"),
        "so_luc_quet_chi_de_so": d.get("quet"),
        "ghi_chu": CW_NOTE_NOW,
    }


def tool_etf_now(code: str | None, top: int) -> dict:
    d = _cw_fetch("/api/etf/bay-gio")
    out = etf_table(d, code, top)
    if "error" in out:
        return out
    out.update(
        truc_tiep=d.get("truc_tiep"),
        luc=d.get("luc_truc_tiep") or d.get("luc"),
        nguon_gia=d.get("nguon"),
        cot_theo_so_bao_cao=d.get("cot_luc_bao_cao"),
    )
    return out


# ---------- "Canh thị trường" (D146): đúng bộ lọc của khối trên trang chủ ----------


def market_watch_view(c: dict | None, q: dict | None, e: dict | None, ps: dict | None, top: int = 10) -> dict:
    """Bốn phần của khối Canh thị trường, cùng luật với app.js veCQHomNay:
    cảnh báo chứng quyền = rẻ bất thường + giảm mạnh của /api/canh-bao (đã loại mã hòa vốn > ngưỡng);
    chứng quyền nên xem xét = dòng nhóm "NÊN XEM XÉT" của bảng trực tiếp; ETF = cột "Đạt" của bảng ETF trực tiếp;
    phái sinh = hợp đồng có tín hiệu đắt/rẻ của trang Cảnh báo (basis lấy từ bảng Phái sinh cùng lượt nếu có)."""
    out: dict = {}
    if c is None or c.get("error"):
        out["canh_bao_chung_quyen"] = {"error": (c or {}).get("error") or "Chưa lấy được cảnh báo"}
        out["phai_sinh_dat_re"] = {"error": "Chưa lấy được cảnh báo phái sinh"}
    else:
        def cw_row(x: dict) -> dict:
            r = _scalars(x)
            for k in ("lech", "giam"):
                if r.get(k) is not None:
                    r[f"{k}_pct"] = _pct(r[k])
            return r

        re_, giam = c.get("cw") or [], c.get("giam_manh") or []
        out["canh_bao_chung_quyen"] = {
            "luc_gia": c.get("luc_gia"),
            "ngoai_gio": c.get("ngoai_gio"),
            "so_re_bat_thuong": len(re_),
            "re_bat_thuong": [cw_row(x) for x in re_[:top]],
            "so_giam_manh": len(giam),
            "giam_manh_hom_nay": [cw_row(x) for x in giam[:top]],
            "loc": f"đã loại mã cần tăng >{(c.get('nguong') or {}).get('cw_hoa_von_toi_da_pct', 20)}% để hòa vốn",
        }
        hd = [x for x in c.get("hd") or [] if x.get("tin_hieu")]
        basis = {}
        for n in (ps or {}).get("nhom") or []:
            for h in n.get("hop_dong") or []:
                basis[h.get("ma")] = h
        rows = []
        for x in hd[:top]:
            ten = x.get("bi_danh") or x.get("ma")
            h = basis.get(ten) or basis.get(x.get("ma")) or {}
            rows.append(
                {
                    "hop_dong": ten,
                    "ket_qua": "Đắt" if x.get("tin_hieu") == "dat" else "Rẻ",
                    "gia": x.get("gia"),
                    "chi_so": x.get("S"),
                    "can_tren_hop_ly": x.get("hop_ly"),
                    "lech_diem": x.get("lech"),
                    "basis": h.get("basis", x.get("basis")),
                    "basis_pt": h.get("basis_pt"),
                    "con_ngay": h.get("con_ngay"),
                    "so_phien": x.get("so_phien"),
                    "etf": x.get("etf"),
                }
            )
        out["phai_sinh_dat_re"] = {"luc": (ps or {}).get("luc"), "so": len(hd), "dong": rows}
    if q is None or q.get("error") or not q.get("co"):
        out["chung_quyen_nen_xem_xet"] = {"error": (q or {}).get("error") or "Chưa có lần quét chứng quyền nào"}
    else:
        xx = [r for r in q.get("cw") or [] if r.get("nhom") == "NÊN XEM XÉT"]
        out["chung_quyen_nen_xem_xet"] = {
            "luc": q.get("luc"),
            "truc_tiep": q.get("truc_tiep"),
            "so": len(xx),
            "dong": [
                _pick(r, ("ma", "cs", "chu_dat_re", "dat_re", "hoa_von", "con_ngay", "gia_mua", "canh_bao"))
                for r in xx[:top]
            ],
        }
    if e is None or e.get("error") or not e.get("co"):
        out["etf_mua_duoc_duoi_nav"] = {"error": (e or {}).get("error") or "Chưa có kết quả ETF"}
    else:
        dat = [h for h in (e.get("chiet_khau") or {}).get("dong") or [] if h.get("Đạt")]
        out["etf_mua_duoc_duoi_nav"] = {
            "luc": e.get("luc_truc_tiep") or e.get("luc"),
            "truc_tiep": e.get("truc_tiep"),
            "nguong": e.get("nguong"),
            "so": len(dat),
            "dong": [
                _pick(h, ("Mã", "Chỉ số", "Giá chào bán", "iNAV", "Chiết khấu mua được %", "Lãi ròng nếu về NAV %", "Mua được đạt ngưỡng (đ)"))
                for h in dat[:top]
            ],
        }
    out["ghi_chu"] = "Cùng bộ lọc với khối Canh thị trường ở trang chủ; danh sách trống nghĩa là lúc này chưa có mã đạt."
    return out


def tool_market_watch() -> dict:
    from valuation.services import web_alerts, web_cw

    try:
        c = web_alerts._shared(False)
    except web_cw.CwServiceError as exc:
        c = {"error": f"Dịch vụ chứng quyền: {exc.detail}"}
    q = _cw_fetch("/api/chung-quyen/bay-gio")
    e = _cw_fetch("/api/etf/bay-gio")
    ps = _cw_fetch("/api/phai-sinh")
    return market_watch_view(c, q, e, None if ps.get("error") else ps)


# ---------- giá trong phiên, dòng tiền, lịch quyền, cổ tức, tài chính, báo cáo AI ----------


def tool_live_now() -> dict:
    """Bảng VN-Index, VN30 và khối VN100 hôm nay (web_live, route /api/truc-tiep; cùng nguồn trang đang dùng)."""
    from valuation.config import load_defaults
    from valuation.services import web_flow, web_live

    roles = {str(r) for r in load_defaults()["web"]["live"].get("ssi_roles") or []}
    snap = web_flow.clean(web_live.snapshot_ssi() if "*" in roles else web_live.snapshot())
    nb = snap.get("noi_bat") or {}
    kn = nb.get("khoi_ngoai") or {}
    return {
        "luc": snap.get("luc"),
        "nguon": snap.get("nguon"),
        "trang_thai_nguon": snap.get("nguon_trang_thai"),
        "trong_gio": snap.get("trong_gio"),
        "chi_so": [
            {**_scalars(x), "ty_le_pct": _pct(x.get("ty_le"), 2)} for x in snap.get("chi_so") or []
        ],
        "vn100_tang_manh": [_scalars(x) for x in nb.get("tang") or []],
        "vn100_giam_manh": [_scalars(x) for x in nb.get("giam") or []],
        "do_rong_vn100": nb.get("do_rong"),
        "khoi_ngoai_hom_nay": {
            "ngay": kn.get("ngay"),
            "rong_ty": _ty(kn.get("rong")),
            "so_ma": kn.get("so_ma"),
            "mua_rong_nhieu": [{"ma": x.get("ma"), "rong_ty": _ty(x.get("rong"))} for x in kn.get("mua") or []],
            "ban_rong_nhieu": [{"ma": x.get("ma"), "rong_ty": _ty(x.get("rong"))} for x in kn.get("ban") or []],
        },
        "ghi_chu": "ty_le_pct: % so với phiên trước; tăng/giảm mạnh và độ rộng tính trên rổ VN100; khối ngoại tỷ đồng, chưa chốt nếu trong giờ.",
        "loi": snap.get("loi"),
    }


def tool_sector_flow(che_do: str) -> dict:
    """Tab Cổ phiếu → Dòng tiền (web_flow.overview, route /api/dong-tien): kết luận, đếm nhãn gom/xả, bản đồ ngành, mã gom/xả."""
    from valuation.services import web_flow

    d = _db_call(web_flow.overview, che_do)
    ten = d.get("ten_nhan") or {}
    tong = {
        f"{k} phiên": {"ngoai_ty": _ty(v.get("f")), "tu_doanh_ty": _ty(v.get("p"))}
        for k, v in (d.get("tong") or {}).items()
        if isinstance(v, dict)
    }
    nganh = [
        {
            "nganh": r.get("sector"),
            "so_ma": r.get("n"),
            "ngoai_ty": _ty(r.get("f")),
            "tu_doanh_ty": _ty(r.get("p")),
            "so_ma_gom": r.get("n_gom"),
            "so_ma_xa": r.get("n_xa"),
            "ma_chi_phoi": r.get("dominant"),
        }
        for r in d.get("nganh") or []
    ]
    ma = d.get("ma") or []

    def dong(r: dict) -> dict:
        cot = r.get("cot") or {}
        return {
            "ma": r.get("ma"),
            "nganh": r.get("nganh"),
            "nhan": ten.get(r.get("nhan"), r.get("nhan")),
            "boi_canh": r.get("boi_canh"),
            "ngoai_ty": _num(cot.get("Ngoại (tỷ)"), 1),
            "tu_doanh_ty": _num(cot.get("Tự doanh (tỷ)"), 1),
        }

    return {
        "che_do": "loại thỏa thuận" if che_do == "loai" else "gồm thỏa thuận",
        "trang_thai": d.get("trang_thai"),
        "ket_luan": d.get("ket_luan"),
        "chi_tiet": d.get("chi_tiet"),
        "dem_nhan": {ten.get(k, k): v for k, v in (d.get("dem_nhan") or {}).items()},
        "tong_cong_don": tong,
        "nganh": nganh,
        "ma_gom": [dong(r) for r in ma if r.get("nhan") in ("gom", "noi_gom")][:15],
        "ma_xa": [dong(r) for r in ma if r.get("nhan") in ("xa", "noi_xa")][:15],
        "cua_so": (d.get("meta") or {}).get("window"),
        "gia_den": (d.get("meta") or {}).get("price_date"),
        "ghi_chu": "Tiền tỷ đồng, cộng dồn cửa sổ; nhãn gom/xả là mô tả dữ liệu quá khứ của web.",
    }


def tool_ticker_flow(ticker: str, che_do: str) -> dict:
    """Tờ mã → nhãn gom/xả, 3 phiếu bằng chứng, dòng tiền 5/20/60 phiên (web_flow.ticker, route /api/co-phieu/{ma}/dong-tien)."""
    from valuation.services import web_flow

    d = _db_call(web_flow.ticker, ticker, che_do)
    if d is None:
        return {"ma": ticker, "error": "Mã không có trong bảng dòng tiền VN100."}
    nhan = d.get("nhan") or {}
    phieu = d.get("phieu") or {}
    return {
        "ma": ticker,
        "nganh": d.get("nganh"),
        "nhan": nhan.get("text"),
        "ly_do_nhan": nhan.get("reason"),
        "boi_canh": d.get("boi_canh"),
        "gia_20_phien_pct": _pct(d.get("ret20")),
        "phieu": {
            ten: (phieu.get(k) or {}).get("chip")
            for k, ten in (("foreign", "Khối ngoại"), ("pv", "Giá và khối lượng"), ("prop", "Tự doanh"), ("rvol", "Khối lượng"))
            if phieu.get(k)
        },
        "huy_hieu": d.get("huy_hieu"),
        "giu_nhan_tu": d.get("giu_tu"),
        "dong_tien_theo_cua_so": [_scalars(r, digits=1) for r in d.get("bang_cua_so") or []],
        "khoi_ngoai_tung_phien_ty": [_ty(v) for v in d.get("tia") or []],
        "che_do": "loại thỏa thuận" if che_do == "loai" else "gồm thỏa thuận",
        "gia_den": d.get("gia_den"),
        "dong_tien_den": d.get("dong_tien_den"),
        "ghi_chu": "khoi_ngoai_tung_phien_ty: cũ đến mới; tiền tỷ đồng.",
    }


def tool_rights_calendar() -> dict:
    """Lịch cổ tức và quyền mua VN100 sắp tới (web_market.upcoming, route /api/lich-quyen)."""
    from valuation.services import web_market

    d = _db_call(web_market.upcoming)
    today = assistant._today()
    rows = []
    for x in d.get("su_kien") or []:
        r = _scalars(x)
        try:  # còn bao nhiêu ngày lịch tới mốc (để AI không phải tự đếm "tuần tới")
            r["con_ngay_lich"] = (pd.Timestamp(str(r.get("ngay"))[:10]).date() - today).days
        except (ValueError, TypeError):
            r["con_ngay_lich"] = None
        rows.append(r)
    return {"hom_nay": today.isoformat(), "so_ngay_toi": d.get("so_ngay"), "su_kien": rows[:40]}


def tool_dividends(ticker: str) -> dict:
    """Tờ mã → Cổ tức và quyền mua (web_valuation.dividends)."""
    from valuation.services import web_valuation

    d = _db_call(web_valuation.dividends, ticker)
    rows = [_scalars(x, ("source_url",)) for x in d.get("su_kien") or []]
    return {"ma": ticker, "so_su_kien": len(rows), "su_kien_gan_nhat": rows[:12]}


def tool_financials(ticker: str) -> dict:
    """Tờ mã → Báo cáo tài chính (web_valuation.financials), tỷ đồng."""
    from valuation.services import web_valuation

    d = _db_call(web_valuation.financials, ticker)
    ls = d.get("lich_su") or {}
    return {
        "ma": ticker,
        "don_vi": d.get("don_vi"),
        "nam": ls.get("headers"),
        "chi_tieu": [
            {"ten": r.get("label"), "gia_tri": [_num(v, 1) for v in r.get("values") or []]}
            for r in ls.get("rows") or []
        ],
    }


def tool_ai_report(ticker: str) -> dict:
    """Bản báo cáo AI ngắn đã lưu của mã (web_ai_report.latest; không sinh mới, không trừ lượt)."""
    from valuation.services import web_ai_report

    r = web_ai_report._public(web_ai_report.latest(ticker))
    if not r:
        return {"ma": ticker, "co": False, "ghi_chu": "Mã chưa có báo cáo AI nào; người dùng bấm Sinh báo cáo AI ở tờ mã (5 lượt/ngày)."}
    text = r.get("van_ban") or r.get("markdown") or r.get("noi_dung") or ""
    return {"ma": ticker, "co": True, "tao_luc": r.get("tao_luc"), "van_ban": str(text)[:2500]}


# ---------- giải thích từ: lấy đúng chữ của web (Hướng dẫn dùng btinvest.vn, 03/12/2026, Phần 5 + 4 tiêu chí) ----------

GLOSSARY: dict[str, tuple[str, str]] = {
    "gom / xả": ("Tiền lớn (khối ngoại, tự doanh, dòng tiền theo giá và khối lượng) đang mua tích lũy / đang bán ra trong 20 phiên. Web chấm bằng 3 phiếu: Khối ngoại · Giá và khối lượng · Tự doanh; nhiều phiếu cùng chiều thì tín hiệu mạnh.", "tờ mã: dòng nhãn gom/xả và phần Ba phiếu làm bằng chứng; mục Cổ phiếu → Dòng tiền"),
    "giá trị hợp lý": ("Giá web tính từ báo cáo tài chính. Cao hơn thị giá = đang rẻ theo mô hình định giá.", "tờ mã: dòng Giá trị hợp lý so với thị giá ở đầu tờ"),
    "upside": ("Upside = giá trị hợp lý ÷ giá − 1: mức chênh giữa giá trị hợp lý và thị giá.", "mục Cổ phiếu → Xếp hạng VN100, cột Upside"),
    "thị giá": ("Giá đang giao dịch trên sàn.", "tờ mã, đầu tờ"),
    "khối ngoại": ("Nhà đầu tư nước ngoài. Mua ròng = mua nhiều hơn bán.", "mục Hôm nay → VN100 hôm nay; tờ mã → phiếu Khối ngoại"),
    "tự doanh": ("Công ty chứng khoán mua bán bằng tiền của chính họ.", "tờ mã → phiếu Tự doanh"),
    "thỏa thuận": ("Lô lớn mua bán ngoài khớp lệnh thường, hay làm số khối ngoại nhảy vọt. Mặc định web Loại thỏa thuận để thấy dòng tiền thật trên bảng giá.", "mục Cổ phiếu → Dòng tiền, nút Loại/Gồm thỏa thuận"),
    "chứng quyền": ("Quyền mua một cổ phiếu ở giá định trước, tới một ngày định trước. Giá rẻ, biến động mạnh.", "mục Chứng quyền"),
    "iv / hv": ("IV: mức dao động thị trường đang kỳ vọng; HV: mức dao động thật 1 năm qua. IV cao hơn HV nhiều = chứng quyền đắt.", "tờ chứng quyền: tiêu chí IV − HV"),
    "hòa vốn": ("Cổ phiếu cơ sở phải tăng bao nhiêu % (tới ngày đáo hạn) thì người mua chứng quyền không lỗ.", "tờ chứng quyền: tiêu chí Hòa vốn"),
    "lệch 20 phiên": ("Chứng quyền đang rẻ hay đắt hơn so với thường lệ 20 phiên gần đây.", "tờ chứng quyền: ô Lệch 20 phiên"),
    "bốn tiêu chí chứng quyền": ("Còn ≥ 60 ngày (đủ thời gian cho cổ phiếu chạy); IV − HV ≤ +3 điểm (không bị định giá đắt so với dao động thật); hòa vốn ≤ 15%; khớp ≥ 10.000 CW (đủ thanh khoản). Nên xem xét = đạt cả 4; Theo dõi = trượt 1; Bỏ qua = trượt nhiều hơn.", "tờ chứng quyền: Bốn tiêu chí, ✓ đạt, ✗ chưa đạt"),
    "rẻ bất thường": ("Chứng quyền đang chào bán thấp hơn hẳn mức lẽ ra tính theo giá cổ phiếu cơ sở; web đã loại mã cần tăng hơn 20% để hòa vốn.", "mục Chứng quyền → Cảnh báo hôm nay; trang chủ → Canh thị trường"),
    "đòn bẩy": ("Cổ phiếu tăng (hoặc giảm) 1% thì chứng quyền tăng (hoặc giảm) khoảng bấy nhiêu %.", "tờ chứng quyền: Số chính"),
    "nav / inav": ("Giá trị tài sản thật của 1 chứng chỉ quỹ ETF (iNAV: cập nhật trong phiên). Web đếm quỹ đang chào bán dưới NAV đủ để lãi từ 2% nếu giá quay về NAV.", "mục ETF"),
    "basis": ("Giá hợp đồng tương lai trừ chỉ số VN30. Âm = hợp đồng rẻ hơn chỉ số.", "mục Phái sinh"),
    "ký quỹ": ("Tiền phải đặt cho 1 hợp đồng tương lai.", "mục Phái sinh"),
    "ato / atc": ("Phiên mở cửa (9:00–9:15) / đóng cửa (14:30–14:45). Lúc này giá chưa khớp liên tục.", "mục Hôm nay"),
    "rsi": ("Chỉ báo sức mạnh giá 14 phiên, từ 0 đến 100; cao là giá đã tăng nhiều gần đây, thấp là giảm nhiều. Web chỉ dùng để mô tả, không phải tín hiệu mua bán.", "tờ mã → Biểu đồ giá"),
    "macd": ("Chênh giữa đường trung bình nhanh và chậm của giá (12 và 26 phiên), so với đường tín hiệu 9 phiên; MACD trên đường tín hiệu là đà giá đang lên.", "tờ mã → Biểu đồ giá, bật MACD"),
    "đường trung bình": ("Giá trung bình N phiên gần nhất (5, 10, 20, 50, 100, 200 phiên). Giá trên nhiều đường trung bình = xu hướng đang khỏe.", "tờ mã → Biểu đồ giá"),
    "độ rộng": ("Số mã VN100 tăng, giảm, đứng giá trong phiên; nhiều mã tăng hơn giảm là thị trường lan tỏa.", "mục Hôm nay → VN100 hôm nay"),
    "bốn trụ cột": ("Bốn mặt web chấm thị trường (vĩ mô, xu hướng, khối ngoại, định giá): thuận, trung tính hay bất lợi; ghép thành câu tóm tắt in đậm ở tab Hôm nay.", "mục Hôm nay → Bốn trụ cột"),
    "nhãn hệ thống": ("Nhãn mô hình định giá của web cho mỗi mã: MUA khi upside ≥ biên an toàn theo bản chất ngành; NẮM GIỮ khi 0 ≤ upside < biên; GIẢM TỶ TRỌNG khi upside âm nhẹ; BÁN khi thấp hơn nữa; Chưa xếp hạng khi chưa đủ dữ liệu.", "tờ mã: dòng Nhãn của hệ thống"),
    "ứng viên tích sản": ("Mã upside cao nhất sau khi loại lỗi dữ liệu, upside quá cao và thanh khoản thấp; tối đa 2 mã mỗi ngành.", "mục Cổ phiếu → Xếp hạng VN100 → Ứng viên tích sản"),
}


def _bo_dau(s: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def tool_glossary(term: str | None) -> dict:
    """Giải thích từ bằng chữ của web (không gọi mạng)."""
    q = _bo_dau(term or "")
    words = [w for w in re.split(r"[^a-z0-9]+", q) if len(w) >= 2]
    hits = []
    for k, (nghia, o_dau) in GLOSSARY.items():
        kk = _bo_dau(k)
        parts = [p.strip() for p in kk.split("/")]
        if any(p and p in q for p in parts) or any(w in kk.split() for w in words if len(w) >= 3):
            hits.append({"tu": k, "nghia": nghia, "xem_tren_web": o_dau})
    return {
        "tu_hoi": term,
        "giai_thich": hits[:4],
        "cac_tu_co_san": [] if hits else list(GLOSSARY),
        "nguon": "Hướng dẫn dùng btinvest.vn (03/12/2026), Phần 5 và tờ chứng quyền",
    }


# ---------- dữ liệu CỦA CHÍNH người đang hỏi ----------


def tool_my_portfolio(udb: Any, user: Any) -> dict:
    """Danh mục của người đang hỏi (cùng hàm route /api/danh-muc). Không bao giờ nhận id người khác."""
    from valuation.db.session import SessionLocalRead
    from valuation.services import web_portfolio

    db = SessionLocalRead()
    try:
        d = web_portfolio.portfolio(udb, db, user)
    except web_portfolio.PortfolioError as exc:
        return {"error": exc.detail}
    finally:
        db.close()
    d = {k: v for k, v in d.items() if k != "chu"}  # tên/email của chủ danh mục không cần cho câu trả lời
    if d.get("trong"):
        d["ghi_chu"] = "Bạn chưa ghi lệnh nào trong Danh mục."
    return d


def tool_my_levels(udb: Any, user: Any) -> dict:
    """Các mức giá cảnh báo người đang hỏi tự đặt, kèm giá bây giờ (cùng hàm route /api/muc-gia)."""
    from valuation.services import web_alerts

    d = web_alerts.levels(udb, user)
    if not d.get("muc"):
        d["ghi_chu"] = "Bạn chưa đặt mức giá cảnh báo nào."
    return d


# ---------- D156: dự đoán đảo chiều của Agent Đảo chiều (đội /srv/team), đọc tệp tóm tắt chỉ đọc ----------

DAO_CHIEU_KHACH = (
    "Tính năng dự đoán đảo chiều đang thử nghiệm (Agent Đảo chiều còn chạy bóng, chưa kiểm chứng đủ), "
    "chưa mở cho tài khoản khách"
)
_TEN_TT = {"crypto": "Crypto", "ck": "Chứng khoán"}
_TEN_CH = {"TANG": "TĂNG", "GIAM": "GIẢM"}


def _reversal_file() -> Any:
    from pathlib import Path

    from valuation.config import load_defaults

    return Path(str(load_defaults()["web"]["chat"].get("reversal_file") or "/data/doi_agent/dao_chieu.json"))


def reversal_view(d: dict, thi_truong: str | None, now: Any = None) -> dict:
    """Phần dữ liệu đưa AI: lọc theo thị trường, thêm tuổi số và câu tỷ lệ đúng lịch sử dựng sẵn (Python, không AI)."""
    import datetime as dt

    from valuation.config import load_defaults

    vn = dt.timezone(dt.timedelta(hours=7))
    now = now or dt.datetime.now(vn)
    tt_all = d.get("thi_truong") or {}
    chon = [thi_truong] if thi_truong in tt_all else list(tt_all)
    out = {k: v for k, v in d.items() if k != "thi_truong"}
    out["thi_truong"] = {k: tt_all[k] for k in chon}
    for k in chon:  # "5/7 nhóm" dạng chữ có sẵn trong dữ liệu để bước kiểm số không coi là ngày 5/7
        for v in (tt_all[k].get("chieu") or {}).values():
            if isinstance(v, dict) and v.get("so_nhom_dat") is not None and v.get("tong_nhom"):
                v["so_nhom_dat_chu"] = f"{v['so_nhom_dat']}/{v['tong_nhom']} nhóm"
    try:
        luc = dt.datetime.fromisoformat(str(d.get("luc_chot"))).replace(tzinfo=vn)
        tuoi = int((now - luc).total_seconds() // 60)
    except (TypeError, ValueError):
        tuoi = None
    out["tuoi_phut"] = tuoi
    toi_da = int(load_defaults()["web"]["chat"].get("reversal_max_age_minutes") or 90)
    if tuoi is None or tuoi > toi_da:
        out["so_cu"] = f"tệp tóm tắt đã cũ hơn {toi_da} phút: số có thể không còn đúng lúc này"
    phan = []
    for k in chon:
        tl = [
            f"{_TEN_CH[ch]} {((v.get('ty_le_dung_lich_su') or {}).get('dung_chieu_7_ngay'))}/"
            f"{((v.get('ty_le_dung_lich_su') or {}).get('so_tin_cham_7_ngay'))}"
            for ch, v in ((tt_all[k].get("chieu") or {}).items())
            if ch in _TEN_CH
        ]
        phan.append(f"{_TEN_TT.get(k, k)} {', '.join(tl)}")
    out["ty_le_dung_chu"] = "; ".join(phan)
    return out


def reversal_footer(data: dict) -> str:
    """Dòng luôn có dưới câu trả lời dùng công cụ reversal: tỷ lệ đúng lịch sử, chế độ chạy bóng, giờ chốt số."""
    ky = (data.get("lich_su") or {}).get("ky") or "12 tháng"
    luc = _fmt_luc(data.get("luc_chot")) or "không rõ"
    bong = "Agent Đảo chiều đang chạy bóng, chưa kiểm chứng đủ" if data.get("che_do") != "that" else "Agent Đảo chiều đã bật gửi tin"
    cu = f" ({data['so_cu']})" if data.get("so_cu") else ""
    return (
        f"**Tỷ lệ đúng lịch sử** ({ky}, đúng chiều sau 7 ngày): {data.get('ty_le_dung_chu') or 'chưa có'}. "
        f"{bong}. Số chốt lúc {luc}{cu}."
    )


def tool_reversal(udb: Any, user: Any, thi_truong: str | None = None) -> dict:
    """Trạng thái đảo chiều cả thị trường (crypto, chứng khoán) do đội xuất ra tệp chỉ đọc. Khách: chưa mở (thử nghiệm)."""
    import json

    from valuation.db.web_user import VAI_KHACH

    if getattr(user, "vai", None) == VAI_KHACH:
        return {"error": DAO_CHIEU_KHACH}
    f = _reversal_file()
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"error": "chưa có tệp dự đoán đảo chiều của đội"}
    except (OSError, ValueError) as exc:
        return {"error": f"không đọc được tệp dự đoán đảo chiều ({type(exc).__name__})"}
    if not isinstance(d, dict) or not isinstance(d.get("thi_truong"), dict):
        return {"error": "tệp dự đoán đảo chiều sai dạng"}
    return reversal_view(d, thi_truong)


USER_TOOLS = {
    "reversal": (
        tool_reversal,
        "Dự đoán ĐẢO CHIỀU CẢ THỊ TRƯỜNG của Agent Đảo chiều (thử nghiệm, chạy bóng): crypto (BTC) và chứng khoán VN "
        "(VN-Index, rổ VN100); mỗi chiều TĂNG (bắt đáy) / GIẢM (bắt đỉnh): trạng thái, số nhóm bằng chứng đạt và tên nhóm, "
        "mốc xác nhận, mốc sai, tin đảo chiều sớm / xác nhận / hủy gần nhất, tỷ lệ đúng lịch sử 12 tháng.",
        '{"thi_truong": "crypto"|"ck"|null}',
    ),
    "my_portfolio": (
        tool_my_portfolio,
        "Danh mục CỦA CHÍNH người đang hỏi: vị thế, giá vốn, lãi lỗ theo giá bây giờ (cổ phiếu, chứng quyền, ETF, hợp đồng).",
        "{}",
    ),
    "my_levels": (
        tool_my_levels,
        "Các mức giá cảnh báo CỦA CHÍNH người đang hỏi đã đặt, kèm giá bây giờ và đã chạm chưa.",
        "{}",
    ),
}


def tools_for(udb: Any, user: Any) -> dict:
    """Bộ công cụ cho một người hỏi: WEB_TOOLS + 3 công cụ đã buộc sẵn người đó (AI không chọn được người khác; D156 thêm reversal, khách bị chặn)."""
    from functools import partial

    return {
        **WEB_TOOLS,
        **{n: (partial(fn, udb, user), desc, args) for n, (fn, desc, args) in USER_TOOLS.items()},
    }


WEB_TOOLS.update(
    {
        # ghi đè 3 công cụ của bot bằng đúng hàm của trang web (bot Discord giữ assistant.TOOLS)
        "valuate": (
            tool_valuate_web,
            "Định giá 1-5 mã như đầu tờ mã: giá, giá trị hợp lý, upside, nhãn của hệ thống (MUA/NẮM GIỮ/GIẢM TỶ TRỌNG/BÁN), cờ dữ liệu.",
            '{"tickers": ["FPT", ...]}',
        ),
        "ranking": (
            tool_ranking_web,
            "Xếp hạng VN100 theo upside (tab Cổ phiếu → Xếp hạng), lọc theo ngành, kèm ứng viên tích sản; include_excluded=true để xem cả mã bị loại.",
            '{"sector": "Ngân hàng"|null, "top": 10, "include_excluded": false}',
        ),
        "macro": (
            tool_macro_web,
            "Vĩ mô như khối Vĩ mô của web: lãi suất Fed, SBV, lợi suất trái phiếu, CPI, tỷ giá, dầu; nhận định nhanh; bản tin vĩ mô đã lưu.",
            "{}",
        ),
        "cw_now": (
            tool_cw_now,
            "Chứng quyền SỐ TRỰC TIẾP (ưu tiên dùng): bảng như tab Chứng quyền lúc này; lọc mã cơ sở, nhóm (nen_xem_xet, theo_doi, bo_qua), xếp re/don_bay/kl/hoa_von; số đếm theo nhóm.",
            '{"underlying": "VRE"|null, "group": "nen_xem_xet"|null, "sort": "re"|null, "top": 10}',
        ),
        "cw_detail_now": (
            tool_cw_detail_now,
            "Một chứng quyền SỐ TRỰC TIẾP (ưu tiên dùng): kết luận, giá mua, giá hợp lý, rẻ/đắt, 4 tiêu chí, lệch 20 phiên, như đầu tờ chứng quyền.",
            '{"code": "CVRE2609"}',
        ),
        "etf_now": (
            tool_etf_now,
            "ETF SỐ TRỰC TIẾP (ưu tiên dùng): chiết khấu so với iNAV, lãi ròng nếu về NAV, quỹ đạt ngưỡng, như tab ETF lúc này; code để xem 1 quỹ.",
            '{"code": "FUEVFVND"|null, "top": 10}',
        ),
        "market_watch": (
            tool_market_watch,
            "Canh thị trường (khối trang chủ): chứng quyền rẻ bất thường và giảm mạnh, chứng quyền nên xem xét, ETF mua được dưới NAV, phái sinh đắt/rẻ — các mã đạt bộ lọc lúc này.",
            "{}",
        ),
        "live_now": (
            tool_live_now,
            "Trong phiên lúc này: VN-Index, VN30 (điểm, thay đổi), mã VN100 tăng/giảm mạnh nhất, độ rộng VN100, khối ngoại ròng hôm nay.",
            "{}",
        ),
        "sector_flow": (
            tool_sector_flow,
            "Dòng tiền tab Cổ phiếu: kết luận 20 phiên, số mã gom/xả, khối ngoại và tự doanh cộng dồn 5/20/60 phiên, bản đồ ngành, mã có dấu hiệu gom/xả.",
            '{"che_do": "loai"|"gom"}',
        ),
        "ticker_flow": (
            tool_ticker_flow,
            "Dấu hiệu gom/xả của 1 mã như tờ mã: nhãn, lý do, 3 phiếu (khối ngoại, giá và khối lượng, tự doanh), dòng tiền 5/20/60 phiên.",
            '{"ticker": "FPT", "che_do": "loai"|"gom"}',
        ),
        "rights_calendar": (
            tool_rights_calendar,
            "Lịch cổ tức, quyền mua VN100 sắp tới (ngày không hưởng quyền, tiền, tỷ lệ).",
            "{}",
        ),
        "dividends": (
            tool_dividends,
            "Cổ tức và quyền mua đã công bố của 1 mã (tờ mã).",
            '{"ticker": "FPT"}',
        ),
        "financials": (
            tool_financials,
            "Báo cáo tài chính nhiều năm của 1 mã (doanh thu, lợi nhuận, ROE, biên…), tỷ đồng.",
            '{"ticker": "FPT"}',
        ),
        "ai_report": (
            tool_ai_report,
            "Báo cáo AI ngắn đã lưu của 1 mã (không sinh mới).",
            '{"ticker": "FPT"}',
        ),
        "glossary": (
            tool_glossary,
            "Giải thích một từ, khái niệm của web (gom/xả, giá trị hợp lý, IV, HV, hòa vốn, NAV, basis, RSI, MACD, 4 tiêu chí chứng quyền, nhãn hệ thống…) bằng chữ của web.",
            '{"term": "IV"}',
        ),
    }
)


# ---------- kiểm tham số cho các công cụ D150 (các công cụ cũ vẫn qua assistant.validate) ----------

_CW_CODE = re.compile(r"[A-Z0-9]{4,12}")


def validate_web(
    plan: Any, universe: frozenset[str], cfg: dict, tools: dict
) -> tuple[list[tuple[str, dict]], list[str]]:
    """Như assistant.validate, thêm luật cho công cụ mới; công cụ của người hỏi không nhận tham số nào."""
    notes: list[str] = []
    raw = plan.get("calls") if isinstance(plan, dict) else None
    if not isinstance(raw, list):
        return [], ["Không hiểu được yêu cầu"]
    if len(raw) > int(cfg["max_calls"]):
        notes.append(f"Chỉ xử lý {cfg['max_calls']} việc đầu tiên")
        raw = raw[: int(cfg["max_calls"])]

    def num(v: Any, default: int, hi: int) -> int:
        try:
            return max(1, min(int(v), hi))
        except (TypeError, ValueError):
            return default

    def one_ticker(v: Any) -> str | None:
        t = str((v[0] if isinstance(v, list) and v else v) or "").upper().strip()
        if t in universe:
            return t
        if t:
            notes.append(f"Bỏ mã ngoài VN100: {t[:10]}")
        return None

    calls: list[tuple[str, dict]] = []
    for c in raw:
        name, a = (c.get("tool"), c.get("args") or {}) if isinstance(c, dict) else (None, {})
        if name not in tools or not isinstance(a, dict):
            notes.append(f"Bỏ công cụ không hỗ trợ: {name}")
            continue
        che_do = "gom" if a.get("che_do") == "gom" else "loai"
        if name == "reversal":
            tt = a.get("thi_truong")
            kw = {"thi_truong": tt if tt in ("crypto", "ck") else None}
        elif name in USER_TOOLS or name in ("market_watch", "live_now", "rights_calendar"):
            kw: dict | None = {}
        elif name == "cw_now":
            und = str(a.get("underlying") or "").upper().strip()
            grp, srt = a.get("group"), a.get("sort")
            kw = {
                "underlying": und if re.fullmatch(r"[A-Z0-9]{3}", und) else None,
                "group": grp if grp in CW_GROUPS else None,
                "sort": srt if srt in CW_SORTS else None,
                "top": num(a.get("top"), 10, int(cfg["cw_max_rows"])),
            }
        elif name == "cw_detail_now":
            code = str(a.get("code") or "").upper().strip()
            kw = {"code": code} if _CW_CODE.fullmatch(code) else None
            if kw is None:
                notes.append("Bỏ mã chứng quyền không hợp lệ")
        elif name == "etf_now":
            code = str(a.get("code") or "").upper().strip()
            kw = {
                "code": code if re.fullmatch(r"[A-Z0-9]{3,12}", code) else None,
                "top": num(a.get("top"), 10, int(cfg["cw_max_rows"])),
            }
        elif name == "sector_flow":
            kw = {"che_do": che_do}
        elif name == "money_flow":
            t = str((a.get("ticker") or "")).upper().strip()
            sec = str(a.get("sector") or "").strip()[:40] or None
            kw = {
                "sessions": num(a.get("sessions"), 1, 60),
                "che_do": che_do,
                "top": num(a.get("top"), 5, int(cfg["max_rows"])),
                "ticker": one_ticker(t) if t else None,
                "sector": sec,
            }
        elif name == "price_reason":
            t = one_ticker(a.get("ticker"))
            kw = {"ticker": t} if t else None
        elif name == "ticker_flow":
            t = one_ticker(a.get("ticker"))
            kw = {"ticker": t, "che_do": che_do} if t else None
        elif name in ("dividends", "financials", "ai_report"):
            t = one_ticker(a.get("ticker"))
            kw = {"ticker": t} if t else None
        elif name == "glossary":
            kw = {"term": str(a.get("term") or "").strip()[:40] or None}
        else:
            sub, n = assistant.validate({"calls": [c]}, universe, {**cfg, "max_calls": 1}, tools)
            calls += sub
            notes += n
            continue
        if kw is not None:
            calls.append((name, kw))
    return calls, notes


# ---------- nguồn, giờ chốt số, "tự kiểm trên web" của từng công cụ ----------

NGUON: dict[str, str] = {
    "valuate": "tờ mã, định giá",
    "ranking": "tab Cổ phiếu → Xếp hạng VN100",
    "price_moves": "giá đóng cửa VN100 trong dữ liệu web",
    "macro": "khối Vĩ mô",
    "consensus": "tờ mã → So với công ty chứng khoán",
    "news": "tiêu đề tin từ nguồn RSS cho phép",
    "daily_report": "báo cáo sáng của hệ thống",
    "market_today": "tab Hôm nay",
    "breadth": "giá đóng cửa VN100",
    "index_movers": "giá đóng cửa VN100 (ước tính theo vốn hóa)",
    "technical": "giá đóng cửa trong dữ liệu web",
    "foreign_flow": "khối ngoại VN100 trong dữ liệu web",
    "foreign_top": "khối ngoại VN100 trong dữ liệu web",
    "cw_list": "tab Chứng quyền, số lúc quét",
    "cw_detail": "tờ chứng quyền, số lúc quét",
    "etf": "tab ETF, số lúc lập báo cáo",
    "futures": "tab Phái sinh",
    "alerts": "Cảnh báo hôm nay",
    "peers": "đợt xếp hạng VN100",
    "cw_now": "tab Chứng quyền, số trực tiếp",
    "cw_detail_now": "tờ chứng quyền, số trực tiếp",
    "etf_now": "tab ETF, số trực tiếp",
    "market_watch": "khối Canh thị trường",
    "live_now": "tab Hôm nay, giá trong phiên",
    "sector_flow": "tab Cổ phiếu → Dòng tiền",
    "ticker_flow": "tờ mã, dòng tiền",
    "rights_calendar": "lịch cổ tức và quyền mua",
    "dividends": "tờ mã → Cổ tức và quyền mua",
    "financials": "tờ mã → Báo cáo tài chính",
    "ai_report": "tờ mã → Báo cáo AI",
    "glossary": "Hướng dẫn dùng btinvest.vn",
    "my_portfolio": "Danh mục của bạn",
    "my_levels": "mức giá cảnh báo của bạn",
    "reversal": "Agent Đảo chiều của đội (chạy bóng)",
}

TU_KIEM: dict[str, str] = {
    "valuate": "gõ mã vào ô Tìm mã → đầu tờ mã: Giá trị hợp lý so với thị giá và Nhãn của hệ thống",
    "ranking": "mục Cổ phiếu → nút Xếp hạng VN100",
    "price_moves": "gõ mã vào ô Tìm mã → Biểu đồ giá và dòng tiền, chọn khung thời gian",
    "macro": "mục Hôm nay → kéo xuống khối Vĩ mô",
    "consensus": "gõ mã vào ô Tìm mã → phần So với công ty chứng khoán",
    "news": "khối Vĩ mô ở mục Hôm nay (bản tin); tiêu đề tin không hiện trên web",
    "daily_report": "mục Hôm nay",
    "market_today": "mục Hôm nay → câu tóm tắt in đậm và Bốn trụ cột",
    "breadth": "mục Hôm nay → VN100 hôm nay (số mã tăng/giảm của phiên)",
    "index_movers": "mục Hôm nay → VN100 hôm nay (Ếch tính thêm phần đóng góp theo vốn hóa, web chưa có bảng này)",
    "technical": "gõ mã vào ô Tìm mã → Biểu đồ giá và dòng tiền, bật MACD",
    "foreign_flow": "gõ mã vào ô Tìm mã → phiếu Khối ngoại và thanh khối ngoại từng phiên",
    "foreign_top": "mục Cổ phiếu → Dòng tiền → Danh sách mã, xếp theo cột Ngoại",
    "cw_list": "mục Chứng quyền → dòng nhỏ \"Lần quét…\"",
    "cw_detail": "gõ mã chứng quyền vào ô Tìm mã → tờ chứng quyền",
    "etf": "mục ETF",
    "futures": "mục Phái sinh",
    "alerts": "mục Chứng quyền → Cảnh báo hôm nay ở trên cùng, hoặc bấm chuông",
    "peers": "mục Cổ phiếu → Xếp hạng VN100, xem các mã cùng ngành",
    "cw_now": "mục Chứng quyền → nút lọc Nên xem xét; dòng đầu ghi \"Trực tiếp lúc …\"",
    "cw_detail_now": "gõ mã chứng quyền vào ô Tìm mã → đầu tờ: kết luận và Bốn tiêu chí (✓ đạt, ✗ chưa đạt)",
    "etf_now": "mục ETF → bảng xếp theo lãi ròng nếu về NAV (đầu tab ghi \"Trực tiếp lúc …\"), bấm quỹ để xem tờ quỹ",
    "market_watch": "mục Hôm nay → khối Canh thị trường ngay dưới 4 ô",
    "live_now": "mục Hôm nay → bảng VN-Index, VN30 và VN100 hôm nay (chấm cạnh \"SSI trực tiếp\" phải xanh)",
    "sector_flow": "mục Cổ phiếu → Dòng tiền: Bản đồ ngành và Danh sách mã có nhãn gom/xả",
    "ticker_flow": "gõ mã vào ô Tìm mã → nhãn gom/xả và Ba phiếu làm bằng chứng",
    "rights_calendar": "mục Hôm nay → Lịch cổ tức và quyền mua VN100 sắp tới",
    "dividends": "tờ mã → Định giá chi tiết → Cổ tức và quyền mua",
    "financials": "tờ mã → Định giá chi tiết → Báo cáo tài chính",
    "ai_report": "tờ mã → Báo cáo AI",
    "glossary": "",
    "my_portfolio": "biểu tượng cặp (Danh mục) trên cùng",
    "my_levels": "chuông → Mức giá tôi đặt",
    "reversal": "",
}

_LUC_KEYS = (
    "luc_chot", "luc", "luc_truc_tiep", "luc_gia", "lan_quet", "gia_den", "den_ngay", "ngay",
    "dot_dinh_gia", "dot_xep_hang", "fv_snapshot", "checked_at", "tao_luc", "ban_tin_luc",
)


def _fmt_luc(v: Any) -> str | None:
    s = str(v or "").strip()
    if not s:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        y, mo, d, h, mi, se = m.groups()
        day = f"{d}/{mo}/{y}"
        return f"{h}:{mi}{':' + se if se else ''} {day}" if h else day
    return s.replace("lúc ", "")[:40]


def luc_chot(data: Any) -> str | None:
    """Giờ chốt số của một kết quả: khóa giờ đầu tiên tìm thấy (ở gốc hoặc một tầng con)."""
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        return None
    for k in _LUC_KEYS:
        if data.get(k):
            return _fmt_luc(data[k])
    for v in data.values():
        if isinstance(v, dict):
            for k in _LUC_KEYS:
                if v.get(k):
                    return _fmt_luc(v[k])
    return None


# ---------- bảng cho "xuất tệp" và bảng ngắn trong chat ----------

def table_of(name: str, data: Any) -> dict | None:
    """Bảng lớn nhất trong kết quả một công cụ: {ten, cot, dong}. Không có bảng (danh sách các dòng) thì None."""
    best: tuple[str, list] | None = None

    def walk(v: Any, path: str, depth: int) -> None:
        nonlocal best
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            if best is None or len(v) > len(best[1]):
                best = (path, v)
        elif isinstance(v, dict) and depth < 2:
            for k, x in v.items():
                walk(x, k, depth + 1)

    walk(data, name, 0)
    if best is None:
        return None
    _, rows = best
    cot: list[str] = []
    for r in rows:
        for k, x in r.items():
            if k not in cot and not isinstance(x, (dict, list)):
                cot.append(k)
    return {
        "ten": NGUON.get(name, name),
        "cot": cot,
        "dong": [[r.get(k) for k in cot] for r in rows],
    }


# ---------- dòng tiền theo cửa sổ: khối ngoại, tự doanh, trong nước (Thư ký giao thêm 03/12/2026 19:09, Chủ hỏi
# "Hôm nay tự doanh làm gì" mà Ếch bản cũ từ chối). Cùng kết quả web_flow._result mà tab Cổ phiếu → Dòng tiền dùng. ----------

STD_WINDOWS = ("5", "20", "60")


def _flow_frame(res: dict, mode: str) -> pd.DataFrame:
    """Bảng dài (mã, ngành, ngày, giá, GTGD, KL, ngoại, tự doanh) từ chuỗi từng mã của kết quả dòng tiền (đồng)."""
    fk, pk = ("f", "p") if mode == "loai" else ("f_gom", "p_gom")
    parts = []
    for ma, tk in (res.get("tickers") or {}).items():
        s = tk.get("series") or {}
        if not s.get("date"):
            continue
        parts.append(
            pd.DataFrame(
                {
                    "ma": ma,
                    "nganh": tk.get("sector"),
                    "ngay": s["date"],
                    "gia": s.get("close"),
                    "gtgd": s.get("gtgd"),
                    "kl": s.get("volume"),
                    "f": s.get(fk),
                    "p": s.get(pk),
                }
            )
        )
    if not parts:
        return pd.DataFrame(columns=["ma", "nganh", "ngay", "gia", "gtgd", "kl", "f", "p"])
    df = pd.concat(parts, ignore_index=True)
    for c in ("gia", "gtgd", "kl", "f", "p"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["ngay"] = df["ngay"].astype(str).str[:10]
    return df


def _days_with(df: pd.DataFrame, col: str, share: float = 0.5) -> list[str]:
    """Các phiên có số `col` ở ít nhất `share` số mã (phiên đang chạy hay chưa có số tự doanh thì không tính)."""
    if df.empty:
        return []
    cov = df.groupby("ngay")[col].apply(lambda s: s.notna().mean())
    return sorted(d for d, v in cov.items() if v >= share)


def flow_window_view(res: dict, sessions: int, mode: str, top: int, ticker: str | None, sector: str | None) -> dict:
    """Khối ngoại, tự doanh, trong nước (= −(ngoại + tự doanh), như analysis.money_flow.implied_domestic) cộng dồn N phiên.

    N = 5, 20, 60: lấy ĐÚNG số tab Cổ phiếu → Dòng tiền đang hiện (modes[mode].totals, flows từng mã); N khác: cộng
    chuỗi từng phiên của cùng kết quả, chỉ trên các phiên có đủ cả số ngoại và tự doanh (số tự doanh của phiên hôm nay
    thường có sau phiên); khối ngoại của phiên mới hơn (chưa có tự doanh) báo riêng.
    """
    df = _flow_frame(res, mode)
    days_both = [d for d in _days_with(df, "p") if d in set(_days_with(df, "f"))]
    days_f = _days_with(df, "f")
    m = (res.get("modes") or {}).get(mode) or {}
    out: dict = {
        "che_do": "loại thỏa thuận" if mode == "loai" else "gồm thỏa thuận",
        "so_phien": sessions,
        "don_vi": "tỷ đồng; trong nước = −(khối ngoại + tự doanh), suy ra",
    }
    std = str(sessions) in STD_WINDOWS
    if std:
        tot = (m.get("totals") or {}).get(str(sessions)) or {}
        win = days_f[-sessions:]
        f, p = tot.get("f"), tot.get("p")
        out["ca_ro_vn100"] = {
            "tu_ngay": win[0] if win else None,
            "den_ngay": win[-1] if win else None,
            "ngoai_ty": _ty(f),
            "tu_doanh_ty": _ty(p),
            "trong_nuoc_ty": _ty(-(f + p)) if f is not None and p is not None else None,
            "gtgd_ty": _ty(tot.get("gtgd"), 0),
            "tu_doanh_phu_gtgd_pct": _pct(tot.get("p_cov"), 0),
            "so_ma_co_so_tu_doanh": tot.get("p_n"),
        }
        if str(sessions) == str((res.get("meta") or {}).get("window")):
            out["dong_tab_dang_hien"] = {"ket_luan": m.get("conclusion"), "chi_tiet": m.get("detail")}
        per = {}
        for ma, tk in (res.get("tickers") or {}).items():
            fl = ((tk.get("flows") or {}).get(str(sessions)) or {}).get(mode) or {}
            per[ma] = (tk.get("sector"), fl.get("f"), fl.get("p"))
    else:
        win = days_both[-sessions:]
        w = df[df["ngay"].isin(win)]
        g = w.groupby("ma").agg(nganh=("nganh", "first"), f=("f", lambda s: s.sum(min_count=1)), p=("p", lambda s: s.sum(min_count=1)), gtgd=("gtgd", "sum"))
        cov = g.loc[g["p"].notna(), "gtgd"].sum() / g["gtgd"].sum() if g["gtgd"].sum() else None
        f, p = g["f"].sum(min_count=1), g["p"].sum(min_count=1)
        out["ca_ro_vn100"] = {
            "tu_ngay": win[0] if win else None,
            "den_ngay": win[-1] if win else None,
            "ngoai_ty": _ty(f),
            "tu_doanh_ty": _ty(p),
            "trong_nuoc_ty": _ty(-(f + p)) if pd.notna(f) and pd.notna(p) else None,
            "gtgd_ty": _ty(g["gtgd"].sum(), 0),
            "tu_doanh_phu_gtgd_pct": _pct(cov, 0) if cov is not None else None,
            "so_ma_co_so_tu_doanh": int(g["p"].notna().sum()),
        }
        per = {ma: (r.nganh, r.f, r.p) for ma, r in g.iterrows()}
        newer = [d for d in days_f if not days_both or d > days_both[-1]]
        if newer:
            nf = df[df["ngay"].isin(newer)].groupby("ma")["f"].sum(min_count=1).dropna()
            out["khoi_ngoai_phien_moi_hon_chua_co_tu_doanh"] = {
                "ngay": newer,
                "ngoai_ty": _ty(nf.sum()),
                "mua_rong_nhieu": [{"ma": k, "ngoai_ty": _ty(v)} for k, v in nf.sort_values(ascending=False).head(top).items() if v > 0],
                "ban_rong_nhieu": [{"ma": k, "ngoai_ty": _ty(v)} for k, v in nf.sort_values().head(top).items() if v < 0],
                "ghi_chu": "Số tự doanh của phiên này chưa có (thường có sau phiên).",
            }
    rows = [
        {"ma": ma, "nganh": n, "ngoai": f, "tu_doanh": p}
        for ma, (n, f, p) in per.items()
        if not sector or sector.lower() in str(n or "").lower()
    ]

    def top_by(key: str, desc: bool) -> list[dict]:
        xs = [r for r in rows if r[key] is not None and pd.notna(r[key]) and ((r[key] > 0) if desc else (r[key] < 0))]
        xs.sort(key=lambda r: r[key], reverse=desc)
        return [{"ma": r["ma"], "nganh": r["nganh"], f"{key}_ty": _ty(r[key])} for r in xs[:top]]

    out["tu_doanh_mua_rong_nhieu"] = top_by("tu_doanh", True)
    out["tu_doanh_ban_rong_nhieu"] = top_by("tu_doanh", False)
    out["ngoai_mua_rong_nhieu"] = top_by("ngoai", True)
    out["ngoai_ban_rong_nhieu"] = top_by("ngoai", False)
    by_sec: dict[str, list[float]] = {}
    for r in rows:
        acc = by_sec.setdefault(r["nganh"] or "?", [0.0, 0.0, 0, 0])
        if r["ngoai"] is not None and pd.notna(r["ngoai"]):
            acc[0] += r["ngoai"]
            acc[2] += 1
        if r["tu_doanh"] is not None and pd.notna(r["tu_doanh"]):
            acc[1] += r["tu_doanh"]
            acc[3] += 1
    out["theo_nganh"] = sorted(
        (
            {"nganh": k, "ngoai_ty": _ty(v[0]) if v[2] else None, "tu_doanh_ty": _ty(v[1]) if v[3] else None,
             "trong_nuoc_ty": _ty(-(v[0] + v[1])) if v[2] and v[3] else None}
            for k, v in by_sec.items()
        ),
        key=lambda x: -(x["tu_doanh_ty"] or 0),
    )
    if ticker:
        own = df[df["ma"] == ticker].sort_values("ngay")
        own = own.assign(gia_pct=own["gia"].pct_change() * 100).tail(min(sessions + 1, 20))
        out["ma"] = {
            "ma": ticker,
            "tung_phien": [
                {
                    "ngay": r.ngay,
                    "gia": _num(r.gia, 0),
                    "gia_pct": _num(r.gia_pct, 1),
                    "kl": _num(r.kl, 0),
                    "ngoai_ty": _ty(r.f),
                    "tu_doanh_ty": _ty(r.p),
                    "trong_nuoc_ty": _ty(-(r.f + r.p)) if pd.notna(r.f) and pd.notna(r.p) else None,
                }
                for r in own.itertuples()
            ],
        }
    return out


def tool_money_flow(sessions: int, che_do: str, top: int, ticker: str | None, sector: str | None) -> dict:
    from valuation.services import web_flow

    return flow_window_view(_db_call(web_flow._result), sessions, che_do, top, ticker, sector)


# ---------- "vì sao X tăng/giảm mạnh": số đo được (giá, khối lượng, dòng tiền, tin) — nguyên nhân để AI suy luận ----------


def _news_cache() -> dict:
    """Tin RSS đã lưu của job xếp hạng (không gọi mạng)."""
    from valuation.services.ranking_store import STORE as RANK_STORE
    from valuation.services.ranking_store import read_json

    return read_json(RANK_STORE / "news.json") or {}


_NAME_DROP = re.compile(
    r"(?i)\b(công ty|cổ phần|ctcp|tổng công ty|tập đoàn|ngân hàng|thương mại|tmcp|chứng khoán|đầu tư|phát triển|và|tnhh|việt nam)\b"
)


def _name_keys(ma: str) -> list[str]:
    from valuation.db.models import Ticker

    name = _db_call(lambda db: db.query(Ticker.company_name).filter(Ticker.ticker == ma).scalar()) or ""
    core = re.sub(r"\s+", " ", _NAME_DROP.sub(" ", name)).strip()
    keys = [ma]
    if len(core.split()) >= 2:
        keys.append(core)
    return keys


def price_reason_view(ma: str, res: dict, bar: dict | None, news: dict, disclosures: dict | None, today: str, days: int = 3) -> dict:
    tk = (res.get("tickers") or {}).get(ma)
    if tk is None:
        return {"ma": ma, "error": "Mã không có trong bảng dòng tiền VN100."}
    df = _flow_frame(res, "loai")
    own = df[df["ma"] == ma].sort_values("ngay")
    own = own.assign(gia_pct=own["gia"].pct_change() * 100, kl_so_tb20=own["kl"] / own["kl"].shift(1).rolling(20, min_periods=5).mean())
    sec = df[df["nganh"] == tk.get("sector")].sort_values(["ma", "ngay"]).copy()
    sec["pct"] = sec.groupby("ma")["gia"].pct_change() * 100
    sec_day = sec.groupby("ngay")["pct"].mean()
    rows = [
        {
            "ngay": r.ngay,
            "gia": _num(r.gia, 0),
            "gia_pct": _num(r.gia_pct, 1),
            "kl": _num(r.kl, 0),
            "kl_gap_tb20_lan": _num(r.kl_so_tb20, 1),
            "ngoai_ty": _ty(r.f),
            "tu_doanh_ty": _ty(r.p),
            "nganh_tb_pct": _num(sec_day.get(r.ngay), 1),
        }
        for r in own.tail(days).itertuples()
    ]
    out: dict = {"ma": ma, "nganh": tk.get("sector"), "cac_phien_gan_nhat": rows}
    if bar and str(bar.get("ngay")) > (rows[-1]["ngay"] if rows else ""):
        g, ref = bar.get("gia"), bar.get("tham_chieu")
        out["phien_dang_chay"] = {
            "ngay": str(bar.get("ngay")),
            "gia": g,
            "tham_chieu": ref,
            "gia_pct": _num((g / ref - 1) * 100, 1) if g and ref else None,
            "kl": bar.get("kl"),
            "ngoai_rong_ty": _ty(bar.get("nn_rong")),
        }
    lab = tk.get("label") or {}
    out["nhan_dong_tien_20_phien"] = {"nhan": lab.get("text"), "ly_do": lab.get("reason"), "boi_canh": tk.get("context")}
    keys = [k.lower() for k in _name_keys(ma)] if news is not None else [ma.lower()]
    lim = (pd.Timestamp(today) - pd.Timedelta(days=days)).date().isoformat()
    tin = [
        {"tieu_de": i.get("title"), "luc": i.get("published"), "url": i.get("url")}
        for i in (news or {}).get("items") or []
        if str(i.get("published") or "")[:10] >= lim
        and any(re.search(rf"(?<!\w){re.escape(k)}(?!\w)", str(i.get("title") or "").lower()) for k in keys)
    ]
    out["tin_lien_quan"] = tin[:8]
    out["tin_kiem_luc"] = (news or {}).get("checked_at")
    cb = [
        {"tieu_de": i.get("title") or (i.get("content") or "")[:120], "ngay": i.get("publishedAt") or i.get("published") or i.get("date")}
        for i in (disclosures or {}).get("items") or []
        if str(i.get("publishedAt") or i.get("published") or i.get("date") or "")[:10] >= lim
    ]
    out["cong_bo_thong_tin"] = cb[:5]
    out["ghi_chu"] = (
        "Số ĐO ĐƯỢC: giá, % thay đổi, khối lượng (gấp bao nhiêu lần trung bình 20 phiên trước), khối ngoại, tự doanh, "
        "trung bình ngành, tin/công bố có trong dữ liệu. Nguyên nhân chỉ là SUY LUẬN từ các số này; không có tin thì nói không có tin."
    )
    return out


def tool_price_reason(ticker: str) -> dict:
    from valuation.services import web_flow, web_live
    from valuation.services.ranking_store import ROOT, read_json

    res = _db_call(web_flow._result)
    try:
        bars, _ = web_live.session_data()
    except Exception:  # noqa: BLE001 — mất bảng giá trong phiên: vẫn trả số các phiên đã chốt
        bars = {}
    # đọc thẳng tệp nhớ tin công bố (cùng tệp valuation.ingest.company_disclosures ghi); không gọi mạng
    try:
        disc = read_json(ROOT / ".disclosures" / f"{ticker}.json") if re.fullmatch(r"[A-Z0-9]{3}", ticker) else None
    except (OSError, ValueError):
        disc = None
    return price_reason_view(ticker, res, bars.get(ticker), _news_cache(), disc, assistant._today().isoformat())


WEB_TOOLS.update(
    {
        "money_flow": (
            tool_money_flow,
            "Dòng tiền theo cửa sổ: TỰ DOANH, khối ngoại, trong nước (nội) cộng dồn N phiên (1 = phiên gần nhất, 5/20/60 = đúng số tab Dòng tiền), cả rổ VN100, theo ngành, mã mua/bán ròng mạnh nhất; ticker để xem từng phiên của 1 mã; sector để lọc ngành.",
            '{"sessions": 1, "che_do": "loai"|"gom", "top": 5, "ticker": "FPT"|null, "sector": "Ngân hàng"|null}',
        ),
        "price_reason": (
            tool_price_reason,
            "Vì sao 1 mã tăng/giảm mạnh: giá và khối lượng 3 phiên gần nhất (kể cả phiên đang chạy), khối ngoại, tự doanh, trung bình ngành, nhãn dòng tiền, tin và công bố thông tin của mã trong 3 ngày.",
            '{"ticker": "VIC"}',
        ),
    }
)
NGUON.update(money_flow="tab Cổ phiếu → Dòng tiền", price_reason="giá, dòng tiền và tin của mã trong dữ liệu web")
TU_KIEM.update(
    money_flow="mục Cổ phiếu → Dòng tiền: dòng tổng khối ngoại, tự doanh; Bản đồ ngành; Danh sách mã xếp theo cột Tự doanh",
    price_reason="gõ mã vào ô Tìm mã → Biểu đồ giá và dòng tiền (bật khối ngoại, tự doanh)",
)
