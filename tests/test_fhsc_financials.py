"""D130: BCTC quý lấy FHSC trước, VCI dự phòng. Không gọi mạng: số FHSC thật lưu ở fixture, tiến trình con giả."""

import datetime as dt
import importlib.util
import json
import math
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from valuation.db.models import FinancialsQuarterly, Ticker
from valuation.db.session import Base
from valuation.ingest import fhsc_bridge, pipeline
from valuation.ingest.normalizer import unpivot_financials
from valuation.ingest.taxonomy import fhsc_to_legacy_long
from valuation.ingest.vnstock_client import vnstock_client

VN = ZoneInfo("Asia/Ho_Chi_Minh")
GOLDEN = json.loads(Path("tests/fixtures/fhsc_bctc_golden_20261128.json").read_text(encoding="utf-8"))
DAY = dt.datetime(2026, 11, 30, 8, 0, tzinfo=VN)
CFG = {"jobs": True, "python": "/bin/echo", "service_hours": ["06:00", "23:59"], "min_interval_sec": 1.4,
       "rate_limit_wait_sec": 30, "rate_limit_retries": 2, "timeout_sec": 60, "cache_ttl_sec": 1800,
       "financials_timeout_sec": 900, "financials_batch": 2, "financials_cache_ttl_sec": 14400,
       "foreign_zero_share": 0.9, "foreign_zero_min_tickers": 20}


def _frame(b, periods=None):
    df = pd.DataFrame(b["rows"])
    if periods:
        df = df[df["period"].isin(periods)].reset_index(drop=True)
    df.attrs.update(source="fhsc", template=b["template"])
    return df


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(fhsc_bridge, "_cfg", lambda: CFG)
    monkeypatch.setattr(fhsc_bridge, "_now", lambda: DAY)
    monkeypatch.delenv("VN100_FHSC_JOBS", raising=False)
    fhsc_bridge.clear()
    yield
    fhsc_bridge.clear()


@pytest.mark.parametrize("b", GOLDEN["bang"], ids=lambda b: f"{b['ma']}-{b['bang']}")
def test_golden_fhsc_khop_so_vci_da_luu(b):
    """Golden (AGENTS §3.8): số FHSC đổi sang chỉ tiêu VCI phải khớp số VCI đã lưu trong DB (Q1 và Q3/2026, HPG mẫu DN,
    VCB mẫu ngân hàng) trong 0,1% — mọi ô có trong kỳ vọng, không chỉ vài chỉ tiêu chính."""
    out = fhsc_to_legacy_long(_frame(b), b["bang"])
    got = {f"{r.period}|{r.line_item}": r.value for r in out.itertuples()}
    assert set(b["ky_vong_vci"]) <= set(got)
    for key, want in b["ky_vong_vci"].items():
        assert math.isclose(got[key], want, rel_tol=1e-3, abs_tol=1e3), (key, got[key], want)


def test_golden_qua_unpivot_ra_dung_dang_db():
    hpg_is = next(b for b in GOLDEN["bang"] if b["ma"] == "HPG" and b["bang"] == "IS")
    long = unpivot_financials(_frame(hpg_is), "IS")
    row = long[(long["line_item"] == "net_sales") & (long["fiscal_year"] == 2026) & (long["fiscal_quarter"] == 3)]
    # Tính tay đối chiếu TCBS (28/11/2026): doanh thu thuần HPG Q3/2026 = 62.214 tỷ đồng
    assert round(row["value"].iloc[0] / 1e9) == 62214
    assert set(long.columns) >= {"line_item", "fiscal_year", "fiscal_quarter", "value"}


def test_thieu_chi_tieu_bat_buoc_hoac_mau_chua_doi_chieu_thi_bao_loi():
    vcb_is = next(b for b in GOLDEN["bang"] if b["ma"] == "VCB" and b["bang"] == "IS")
    df = _frame(vcb_is)
    df = df[df["id"] != "IS_NET_INTEREST_INCOME"]
    df.attrs.update(source="fhsc", template="TCTD")
    with pytest.raises(ValueError, match="bắt buộc"):
        fhsc_to_legacy_long(df, "IS")
    other = _frame(vcb_is)
    other.attrs["template"] = "CTCK"
    with pytest.raises(ValueError, match="chưa đối chiếu"):
        fhsc_to_legacy_long(other, "IS")


def _fin_item(ticker, kind, b, template=None):
    return json.dumps({"ticker": ticker, "kind": kind, "profile": "v5", "template": template or b["template"],
                       "rows": b["rows"]})


def test_prefetch_financials_chi_giu_ky_moi_hon_db_va_chia_lo():
    bs = next(b for b in GOLDEN["bang"] if b["ma"] == "HPG" and b["bang"] == "BS")
    batches = []

    def run(cmd, **kw):
        req = json.loads(kw["input"])
        batches.append((sorted(req["starts"]), req["kinds"], kw["timeout"]))
        lines = [_fin_item(t, k, bs) for t in req["starts"] for k in req["kinds"]]
        return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(lines), stderr="")

    after = {"AAA": {"BS": "2026-Q1"}, "BBB": {"BS": "2026-Q3"}, "CCC": {"IS": "2026-Q2"}}
    stats = fhsc_bridge.prefetch_financials(after, now=DAY, run=run)
    assert batches == [(["AAA", "BBB"], ["fin_BS"], 900), (["CCC"], ["fin_IS"], 900)]  # lô 2 mã, hạn giờ riêng
    assert stats["skipped"] is None and stats["ok"] == 3
    assert fhsc_bridge.cached("AAA", "fin_BS", "")["period"].unique().tolist() == ["2026-Q3"]  # chỉ kỳ mới hơn DB
    assert fhsc_bridge.cached("BBB", "fin_BS", "").empty  # DB đã có Q3 → không có gì mới
    assert fhsc_bridge.cached("AAA", "fin_BS", "").attrs["template"] == "DN"


def test_prefetch_financials_ngoai_gio_thi_bo_qua_het():
    stats = fhsc_bridge.prefetch_financials({"AAA": {"BS": "2026-Q2"}}, now=DAY.replace(hour=0, minute=30),
                                            run=lambda *a, **k: pytest.fail("không được gọi FHSC ngoài giờ"))
    assert stats["skipped"].startswith("ngoài giờ")


def test_get_financials_dung_fhsc_khi_hop_le_va_vci_khi_khong(monkeypatch):
    vcb_is = next(b for b in GOLDEN["bang"] if b["ma"] == "VCB" and b["bang"] == "IS")
    good = _frame(vcb_is)
    fhsc_bridge._CACHE[("VCB", "fin_IS")] = ("2026-Q2", DAY, good)
    hit = vnstock_client.get_financials("VCB", "IS", "quarter")
    assert hit.attrs["source"] == "fhsc" and hit["period"].unique().tolist() == ["2026-Q3"]

    bad = good.copy()
    bad.attrs.update(source="fhsc", template="CTCK")  # mẫu chưa đối chiếu → phải đi VCI
    fhsc_bridge._CACHE[("SSI", "fin_IS")] = ("2026-Q2", DAY, bad)
    vci = pd.DataFrame({"item_id": ["net_sales"], "2026-Q3": [1.0]})
    monkeypatch.setattr("valuation.ingest.vnstock_client._call_with_rate_limit_retry", lambda fn: vci)
    monkeypatch.setattr(vnstock_client, "_ensure_api_key", lambda: None)
    assert vnstock_client.get_financials("SSI", "IS", "quarter") is vci


def test_run_ingest_ghi_nguon_fhsc_va_quet_sau_van_xin_vci(monkeypatch):
    """Kỳ mới chỉ có dòng FHSC (chỉ các chỉ tiêu đã ánh xạ) → đợt quét sau vẫn xin VCI bổ sung chỉ tiêu còn lại."""
    from valuation.ingest import weekly_updater

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(pipeline, "SessionLocalWrite", factory)
    with factory() as db:
        db.add(Ticker(ticker="HPG", company_name="HPG", is_vn100=True))
        db.commit()
    hpg_is = next(b for b in GOLDEN["bang"] if b["ma"] == "HPG" and b["bang"] == "IS")
    fhsc_bridge._CACHE[("HPG", "fin_IS")] = ("2026-Q2", DAY, _frame(hpg_is))

    res = pipeline.run_ingest("HPG", ["financials"], include_yearly=False, statements=("IS",))
    assert res["financials"]["IS"]["quarter"]["source"] == "fhsc"
    with factory() as db:
        src = {r[0] for r in db.query(FinancialsQuarterly.source).all()}
        assert src == {"fhsc"}
        due = weekly_updater.statements_due(db, ["HPG"], dt.date(2026, 11, 30))
    assert "IS" in due["HPG"]  # chỉ có FHSC ở Q3 → còn xin VCI


def test_fetch_script_tai_bctc_qua_fundamental():
    spec = importlib.util.spec_from_file_location("fhsc_fetch", "scripts/fhsc_fetch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    asked = []

    class Eq:
        def __init__(self, t):
            self.t = t

        def income_statement(self, period):
            asked.append((self.t, period))
            df = pd.DataFrame([{"period": "2026-Q3", "id": "IS_NET_REVENUE", "unit": "VNĐ", "value": 1.0}])
            df.attrs.update(template="DN", profile="v5")
            return df

    class Fund:
        def equity(self, t):
            return Eq(t)

    req = {"starts": {"HPG": ""}, "kinds": ["fin_IS"], "min_interval_sec": 0, "rate_limit_wait_sec": 0,
           "rate_limit_retries": 0}
    out = list(mod.fetch_all(req, lambda: pytest.fail("không dùng Market cho BCTC"), sleep=lambda s: None,
                             fundamental=Fund))
    assert asked == [("HPG", "quarter")]
    assert out[0]["template"] == "DN" and out[0]["rows"][0]["id"] == "IS_NET_REVENUE"
