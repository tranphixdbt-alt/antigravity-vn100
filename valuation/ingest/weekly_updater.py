"""
Weekly Auto Updater Module — Tự động cập nhật BCTC, Giá & Báo cáo Định giá CTCK hàng tuần.
"""

import datetime as dt
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import distinct, func
from sqlalchemy.orm import Session

from valuation.db.models import FinancialsQuarterly, Ticker
from valuation.ingest.pipeline import latest_ended_quarter, run_ingest
from valuation.ingest.scrapers import broker_24hmoney, broker_simplize

logger = logging.getLogger("weekly_updater")

# Nguồn khuyến nghị CTCK, chạy tuần tự. Mỗi nguồn bọc try/except RIÊNG để một
# nguồn chết (đổi HTML, sập API) không làm mất nốt dữ liệu của nguồn kia.
# Simplize bổ sung ~12 CTCK mà 24hmoney không có (FPTS, MAS, BVSC, KIS,
# YUANTA, DSC...) — nhiều mã hiện chỉ có 1-3 CTCK nên median rất nhiễu.
_CONSENSUS_SOURCES = (
    ("24HMONEY", broker_24hmoney.import_broker_reports),
    ("SIMPLIZE", broker_simplize.import_reports),
)


_STATEMENTS = ("BS", "IS", "CF")


def _latest_quarters(db_read: Session, tickers: list[str]) -> dict[tuple[str, str], tuple[tuple[int, int], bool]]:
    """{(mã, bảng): ((năm, quý) mới nhất, kỳ đó có dòng từ VCI hay không)} — quý 0 (năm) không tính."""
    rows = (
        db_read.query(
            FinancialsQuarterly.ticker,
            FinancialsQuarterly.statement,
            func.max(FinancialsQuarterly.fiscal_year * 10 + FinancialsQuarterly.fiscal_quarter),
        )
        .filter(FinancialsQuarterly.ticker.in_(tickers), FinancialsQuarterly.fiscal_quarter > 0)
        .group_by(FinancialsQuarterly.ticker, FinancialsQuarterly.statement)
        .all()
    )
    out = {}
    for t, s, v in rows:
        if v is None:
            continue
        y, q = int(v) // 10, int(v) % 10
        has_vci = (
            db_read.query(FinancialsQuarterly.ticker)
            .filter(
                FinancialsQuarterly.ticker == t, FinancialsQuarterly.statement == s,
                FinancialsQuarterly.fiscal_year == y, FinancialsQuarterly.fiscal_quarter == q,
                FinancialsQuarterly.source != "fhsc",
            )
            .first()
            is not None
        )
        out[(t, s)] = ((y, q), has_vci)
    return out


def statements_due(db_read: Session, tickers: list[str], today: dt.date) -> dict[str, tuple[str, ...]]:
    """D129: loại BCTC mỗi mã còn cần tải = bảng chưa có quý gần nhất đã kết thúc.

    Mỗi lời gọi `Finance(get_all=True)` kéo lại toàn bộ lịch sử, mà ghi DB là DO NOTHING (không ghi đè kỳ đã lưu),
    nên xin lại bảng đã có quý mới nhất không thêm được gì, chỉ tốn ~300 lời gọi Vietcap mỗi đợt quét — đúng chỗ
    nguồn trả 418/quá giờ chờ (23/11 và 26/11/2026: 45–47/100 mã "một phần" dù DB đã đủ Q3/2026 cả 100 mã).
    Mùa báo cáo (DB chưa có quý vừa kết thúc) vẫn xin đủ như cũ.
    D130: quý mới nhất chỉ có dòng FHSC (chỉ các chỉ tiêu đã ánh xạ) → vẫn xin VCI để bổ sung chỉ tiêu còn lại.
    """
    target = latest_ended_quarter(today)
    latest = _latest_quarters(db_read, tickers)
    return {
        t: tuple(
            s for s in _STATEMENTS
            if (t, s) not in latest or latest[(t, s)][0] < target or not latest[(t, s)][1]
        )
        for t in tickers
    }


def _today_vn() -> dt.date:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()


def run_weekly_auto_update(
    db_read: Session,
    db_write: Session = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    max_tickers: int | None = None,
) -> dict[str, Any]:
    """
    Chạy cập nhật dữ liệu hàng tuần cho các mã VN100:
    1. Cập nhật Giá thị trường & Dòng tiền mới nhất.
    2. Cập nhật BCTC Quý/Năm mới nhất.
    3. Crawl Báo cáo & Khuyến nghị mới nhất của các CTCK vào consensus_history.
    """
    logger.info("--- BẮT ĐẦU CẬP NHẬT TỰ ĐỘNG HÀNG TUẦN ---")

    tickers_query = (
        db_read.query(Ticker.ticker)
        .filter(Ticker.is_vn100)
        .order_by(Ticker.ticker.asc())
        .all()
    )
    tickers = [t[0] for t in tickers_query]
    vn100 = set(tickers)

    if max_tickers and max_tickers > 0:
        tickers = tickers[:max_tickers]

    total = len(tickers)
    success_count = 0
    partial_count = 0
    fail_count = 0
    have_financials = {
        row[0] for row in db_read.query(distinct(FinancialsQuarterly.ticker)).all()
    }
    consensus_counts: dict[str, int] = {name: 0 for name, _ in _CONSENSUS_SOURCES}
    consensus_errors: list[str] = []
    missing: dict[str, list[str]] = {}
    from valuation.config import sotp_holding_tickers

    subs = sorted(sotp_holding_tickers() - vn100)
    due = statements_due(db_read, tickers + subs, _today_vn())
    fin_skipped = sorted(t for t in tickers if not due[t])
    # D130: BCTC quý lấy FHSC trước (mã đã có lịch sử; mã mới cần cả dữ liệu năm → VCI), VCI dự phòng.
    latest = _latest_quarters(db_read, [t for t in tickers + subs if due[t]])
    fin_after = {
        t: {s: "%d-Q%d" % latest[(t, s)][0] for s in due[t] if (t, s) in latest}
        for t in tickers + subs
        if due[t] and t in have_financials
    }
    fin_after = {t: v for t, v in fin_after.items() if v}

    from valuation.ingest import fhsc_bridge
    from valuation.ingest.pipeline import _incremental_price_start

    # D95: tải trước giá + khối ngoại + tự doanh cả rổ từ FHSC; mã thiếu/lỗi tự đi VCI trong run_ingest.
    if progress_callback:
        progress_callback(0, total, "Đang tải trước giá & dòng tiền từ FHSC...")
    fhsc_stats = fhsc_bridge.prefetch(
        {t: _incremental_price_start(t) for t in tickers}, ["prices", "foreign", "prop"]
    )
    fhsc_fin_stats = None
    fin_sources: dict[str, int] = {}
    if fin_after:
        if progress_callback:
            progress_callback(0, total, f"Đang tải trước BCTC {len(fin_after)} mã từ FHSC...")
        fhsc_fin_stats = fhsc_bridge.prefetch_financials(fin_after)

    for idx, ticker in enumerate(tickers, start=1):
        status_msg = f"Đang cập nhật {ticker} ({idx}/{total})..."
        logger.info(status_msg)
        if progress_callback:
            progress_callback(idx, total, status_msg)

        try:
            # 1. Ingest Giá & BCTC
            ingest_result = run_ingest(
                ticker,
                data_types=["prices", "financials"] if due[ticker] else ["prices"],
                incremental=True,
                include_yearly=ticker not in have_financials,
                statements=due[ticker],
            )

            for part in (ingest_result.get("financials") or {}).values():
                src = (part.get("quarter") or {}).get("source")
                if (part.get("quarter") or {}).get("status") == "UPDATED" and src:
                    fin_sources[src] = fin_sources.get(src, 0) + 1

            # 2. Ingest Báo cáo định giá CTCK — từng nguồn độc lập
            for source_name, importer in _CONSENSUS_SOURCES:
                try:
                    recs = importer(ticker) or []
                    consensus_counts[source_name] += len(recs)
                except Exception as e_broker:
                    msg = f"{source_name}/{ticker}: {e_broker}"
                    logger.warning(f"Lỗi crawl báo cáo CTCK — {msg}")
                    consensus_errors.append(msg)

            if ingest_result["status"] != "SUCCESS":
                # D121: ghi rõ mã nào thiếu phần nào (giá, dòng tiền, BCTC BS/IS/CF) để quét bù đúng phần.
                missing[ticker] = missing_parts(ingest_result["errors"])
            if ingest_result["status"] == "SUCCESS":
                success_count += 1
            elif ingest_result["status"] == "PARTIAL":
                partial_count += 1
                logger.warning(
                    "Cập nhật một phần %s: %s",
                    ticker,
                    ingest_result["errors"],
                )
            else:
                fail_count += 1
            time.sleep(1.0)  # Giảm tải cho API server & web scrapers
        except Exception as e:
            logger.error(f"Lỗi cập nhật {ticker}: {e}")
            fail_count += 1

    # VNINDEX có is_vn100=0 nên vòng trên bỏ qua → chuỗi chỉ số từng đứng im (D51).
    vni = run_ingest("VNINDEX", data_types=["prices"], include_market_flows=False)
    if vni["prices"]["status"] != "UPDATED":
        logger.warning("Không cập nhật được VNINDEX: %s", vni["prices"])

    # Công ty con niêm yết ngoài VN100 khai trong config/sotp_holdings.yaml cũng is_vn100=0: không làm mới
    # thì giá cũ → SOTP_HOLDINGS_STALE chặn tập đoàn mẹ. Ingest với is_vn100=False (không đổi rổ).
    sotp_subs: dict[str, str] = {}
    for sub in subs:
        try:
            sub_result = run_ingest(
                sub,
                data_types=["prices", "financials"] if due[sub] else ["prices"],
                incremental=True,
                include_yearly=sub not in have_financials,
                statements=due[sub],
                include_market_flows=False,
                is_vn100=False,
            )
            sotp_subs[sub] = sub_result["status"]
        except Exception as e:  # noqa: BLE001 — cô lập từng mã như vòng VN100; lỗi ghi log + FAILED trong kết quả
            logger.error(f"Lỗi cập nhật công ty con SOTP {sub}: {e}")
            sotp_subs[sub] = "FAILED"
        if sotp_subs[sub] != "SUCCESS":
            logger.warning("Cập nhật công ty con SOTP %s: %s", sub, sotp_subs[sub])

    # Sự kiện cổ tức/quyền trước đây chỉ làm mới khi mở từng mã → 85/100 mã đứng ở 30/08 và lịch
    # quyền VN100 thiếu các đợt công bố mới. Theo TTL nên mã vừa kiểm tra không gọi lại nguồn.
    if db_write is not None:
        from valuation.ingest.corporate_actions import backfill_vn100_corporate_actions

        ca = backfill_vn100_corporate_actions(db_write)
        if ca.get("error"):
            logger.warning("Cập nhật sự kiện cổ tức/quyền lỗi %s mã: %s", ca["error"], ca)

    consensus_summary = ", ".join(f"{k}={v}" for k, v in consensus_counts.items())
    # BCTC/giá công ty con SOTP đứng yên làm lệch kỳ với tập đoàn mẹ → không được báo SUCCESS tổng.
    subs_bad = sorted(sub for sub, status in sotp_subs.items() if status != "SUCCESS")
    summary_msg = (
        f"Hoàn tất cập nhật hàng tuần: {success_count}/{total} mã đầy đủ, "
        f"{partial_count} mã một phần, {fail_count} mã thất bại. "
        f"Công ty con SOTP chưa cập nhật đủ: {len(subs_bad)}/{len(sotp_subs)}"
        f"{' (' + ', '.join(subs_bad) + ')' if subs_bad else ''}. "
        f"Khuyến nghị CTCK thu được: {consensus_summary}. "
        f"BCTC đã đủ quý gần nhất, không tải lại: {len(fin_skipped)}/{total} mã."
        + (f" Bảng BCTC quý đã tải theo nguồn: {fin_sources}." if fin_sources else "")
    )
    logger.info(summary_msg)

    fhsc_bridge.clear()
    return {
        "fhsc": fhsc_stats,
        "fhsc_financials": fhsc_fin_stats,
        "financials_sources": fin_sources,
        "status": "SUCCESS" if not (partial_count or fail_count or subs_bad) else "PARTIAL",
        "total": total,
        "success_count": success_count,
        "partial_count": partial_count,
        "fail_count": fail_count,
        "consensus": {**consensus_counts, "errors": consensus_errors},
        "sotp_subs": sotp_subs,
        "financials_skipped": fin_skipped,
        "missing": missing,
        "missing_summary": summarize_missing(missing),
        "message": summary_msg,
    }


def missing_parts(errors: list[dict]) -> list[str]:
    """Tên ngắn các phần lỗi của một mã: 'giá', 'dòng tiền', 'BCTC BS quý'… (theo thứ tự gặp, không trùng)."""
    out: list[str] = []
    for e in errors:
        comp = e.get("component")
        if comp == "financials":
            name = f"BCTC {e.get('statement')} {'quý' if e.get('period') == 'quarter' else 'năm'}"
        else:
            name = {"prices": "giá", "market_flows": "dòng tiền"}.get(str(comp), str(comp))
        if name not in out:
            out.append(name)
    return out


def summarize_missing(missing: dict[str, list[str]]) -> dict[str, int]:
    """{phần: số mã thiếu phần đó}, để status.json cho thấy lỗi nằm ở đâu (vd 'BCTC IS quý': 21)."""
    count: dict[str, int] = {}
    for parts in missing.values():
        for p in parts:
            count[p] = count.get(p, 0) + 1
    return dict(sorted(count.items(), key=lambda kv: -kv[1]))
