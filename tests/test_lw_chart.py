"""Biểu đồ Lightweight Charts (D90): dữ liệu các tầng dựng ở Python — kiểm bằng số tay."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd

from valuation.views import lw_chart
from valuation.views.money_flow import _LAYER_TITLE, LAYERS, chart_slice


def _history() -> pd.DataFrame:
    idx = pd.to_datetime(["2026-10-28", "2026-10-29", "2026-10-30"])
    return pd.DataFrame(
        {
            "open": [100.0, 102.0, 101.0],
            "high": [103.0, 104.0, 102.0],
            "low": [99.0, 100.0, 97.0],
            "close": [102.0, 101.0, 98.0],
            "vol_match": [1000.0, 2000.0, 1500.0],
            "vol_deal": [0.0, 500.0, np.nan],
            "f": [2e9, -1e9, np.nan],
            "f_block": [np.nan, -3e9, 1e9],
            "p": [1e9, 1e9, -2e9],
            "p_block": [np.nan, np.nan, np.nan],
            "dom": [-3e9, 0.0, np.nan],
            "cmf": [0.1, -0.2, 0.05],
            "big_block": [False, True, False],
            "event": [None, None, "cổ tức tiền"],
            "MA20": [np.nan, 101.0, 100.0],
            "MA50": [np.nan, np.nan, np.nan],
            "MACD": [0.1, 0.2, 0.0],
            "MACD_SIGNAL": [0.1, 0.1, 0.1],
            "MACD_HIST": [0.0, 0.1, -0.1],
            "source": ["exact"] * 3,
        },
        index=idx,
    )


def _payload(layers: list[str], mode: str = "gom") -> dict:
    v = chart_slice(_history(), 3)
    return lw_chart.build_payload(
        v, layers, mode, titles=_LAYER_TITLE, helps={}, order=LAYERS
    )


def test_stacked_deal_matches_plotly_relative_bars() -> None:
    # Tính tay: cùng dấu −1 & −3 → cột tím −4 (lộ phần −3); thiếu khớp → thỏa thuận riêng +1; khác dấu → giữ.
    out = lw_chart.stacked_deal(
        pd.Series([-1.0, np.nan, 2.0]), pd.Series([-3.0, 1.0, -0.5])
    )
    assert out.tolist() == [-4.0, 1.0, -0.5]


def test_panes_follow_layer_order_and_nan_is_skipped() -> None:
    p = _payload(["Ai gom/xả", "Khối ngoại"])
    assert [x["key"] for x in p["panes"]] == ["Giá", "Khối ngoại", "Ai gom/xả"]
    ma50 = p["panes"][0]["series"][2]["data"]
    assert ma50 == []  # NaN không vẽ thành 0
    f_net = p["panes"][1]["series"][1]["data"]
    assert [(d["time"], d["value"], d["color"]) for d in f_net] == [
        ("2026-10-28", 2.0, lw_chart._UP),
        ("2026-10-29", -1.0, lw_chart._DOWN),
    ]
    cum = {d["time"]: d["value"] for d in p["panes"][1]["series"][2]["data"]}
    # Gồm: 2 → 2 + (−1 − 3) = −2 → −2 + 1 = −1 (tỷ)
    assert cum == {"2026-10-28": 2.0, "2026-10-29": -2.0, "2026-10-30": -1.0}
    assert p["panes"][2].get("symmetric") is True


def test_candle_markers_only_ex_rights() -> None:
    # D147: bỏ chấm "TT" thỏa thuận lớn trên nến (ký hiệu loại thỏa thuận nay ở cột KL, "TT" = hỗn hợp)
    markers = _payload([])["panes"][0]["series"][0]["markers"]
    assert [(m["time"], m["text"]) for m in markers] == [("2026-10-30", "cổ tức tiền")]


def test_loai_mode_keeps_deal_volume_but_not_flow_deal() -> None:
    # D147: KL thỏa thuận luôn hiện trên cột KL; tầng khối ngoại/tự doanh vẫn chỉ cộng thỏa thuận ở chế độ Gồm
    p = _payload(["Khối lượng", "Khối ngoại"], mode="loai")
    titles = [s["options"]["title"] for pane in p["panes"] for s in pane["series"]]
    assert "KL thỏa thuận" in titles and "Thỏa thuận" not in titles


def test_deal_kind_markers_and_tips_on_volume() -> None:
    # MWG 02/12/2026 (Vietcap, gọi thật 03/12): khớp 1.930.367, thỏa thuận 3.114.000 cp / 224.781.534.800 đ,
    # ngoại mua = bán thỏa thuận 57.400 → NN↔NN 57.400, TN 3.056.600 (98,2%) → ký hiệu "TN".
    # Giá bq thỏa thuận 224.781.534.800 / 3.114.000 = 72.184,2; khớp 133.371.724.800 / 1.930.367 = 69.091,4
    # → cao hơn (72.184,2 / 69.091,4 − 1) = +4,5%.
    h = _history()
    h["vol_match"] = [1000.0, 1_930_367.0, 1500.0]
    h["vol_deal"] = [0.0, 3_114_000.0, np.nan]
    h["deal_is_lb"] = False
    for k in ("NN↔NN", "NN mua", "NN bán", "TD↔TD", "TD mua", "TD bán", "TN"):
        h[f"dk:{k}"] = np.nan
    h.loc["2026-10-29", "dk:NN↔NN"] = 57_400.0
    h.loc["2026-10-29", ["dk:NN mua", "dk:NN bán", "dk:TD↔TD", "dk:TD mua", "dk:TD bán"]] = 0.0
    h.loc["2026-10-29", "dk:TN"] = 3_056_600.0
    h["deal_kind"] = [None, "TN", None]
    h["deal_px"] = [np.nan, 224_781_534_800 / 3_114_000, np.nan]
    h["match_px"] = [np.nan, 133_371_724_800 / 1_930_367, np.nan]
    v = chart_slice(h, 3)
    p = lw_chart.build_payload(v, ["Khối lượng"], "loai", titles=_LAYER_TITLE, helps={}, order=LAYERS)
    deal = p["panes"][0]["series"][0]
    assert deal["options"]["title"] == "KL thỏa thuận" and deal["legend"] is False
    assert [(d["time"], d["value"]) for d in deal["data"]] == [("2026-10-29", 5_044_367.0)]
    assert "labels" not in deal and "tips" not in deal
    # D148: nhãn và chú thích nằm trên nến, có cả khi tắt tầng Khối lượng
    for layers in (["Khối lượng"], []):
        q = lw_chart.build_payload(v, layers, "loai", titles=_LAYER_TITLE, helps={}, order=LAYERS)
        price = next(s for s in q["panes"][0]["series"] if s["type"] == "Candlestick")
        assert [(m["time"], m["text"], m["position"], m["prio"]) for m in price["labels"]] == [
            ("2026-10-29", "TN", "aboveBar", 3_114_000.0)
        ]
    price = next(s for s in p["panes"][0]["series"] if s["type"] == "Candlestick")
    assert price["tips"] == {
        "2026-10-29": "KL thỏa thuận: 3.114.000 cp · TN 98%, NN↔NN 2% · giá bq 72.184 (+4,5% so giá khớp bq)"
    }


def test_html_is_self_contained_and_escapes_script_close() -> None:
    payload = _payload(["MACD"])
    payload["panes"][0]["title"] = "</script><script>alert(1)</script>"
    html = lw_chart.render_html(payload, dark=False)
    assert "TradingView Lightweight Charts" in html and "https://unpkg" not in html
    data = html.split("const P = ", 1)[1].split(", D = ", 1)[0]
    assert "</script>" not in data and json.loads(data.replace("<\\/", "</"))["panes"][
        0
    ]["title"].startswith("</")


def test_volume_overlays_price_pane_instead_of_own_pane() -> None:
    p = _payload(["Khối lượng", "Khối ngoại"])
    assert [x["key"] for x in p["panes"]] == ["Giá", "Khối ngoại"]
    price = p["panes"][0]["series"]
    # Gồm: cột tím thỏa thuận rồi KL khớp, đều trước nến (vẽ phía sau), cùng thang "vol" ở đáy.
    assert [s["options"]["title"] for s in price[:3]] == [
        "KL thỏa thuận",
        "KL khớp",
        "Giá",
    ]
    assert {s["scale"] for s in price[:2]} == {"vol"} and price[1]["margins"][
        "top"
    ] == 0.78
    # khớp + thỏa thuận, chỉ phiên có thỏa thuận (D147)
    assert [(d["time"], d["value"]) for d in price[0]["data"]] == [("2026-10-29", 2500.0)]


def test_volume_profile_checked_by_hand() -> None:
    # A: 10–12, 100 cp, tăng → 50/50 vào hàng 10–11, 11–12. B: 11–13, 50 cp, giảm → 25/25 vào 11–12, 12–13.
    # Tổng hàng: 50, 75, 25 → POC 11–12 (giữa 11,5). VA 70% × 150 = 105: 75 + max(trên 25, dưới 50) = 125.
    idx = pd.to_datetime(["2026-10-28", "2026-10-29"])
    v = pd.DataFrame(
        {
            "open": [10.5, 12.5],
            "high": [12.0, 13.0],
            "low": [10.0, 11.0],
            "close": [11.5, 11.5],
            "vol_match": [100.0, 50.0],
        },
        index=idx,
    )
    vp = lw_chart.volume_profile(v, rows=3, value_area=0.70)
    assert [(r["up"], r["down"], r["va"]) for r in vp["rows"]] == [
        (50.0, 0.0, True),
        (50.0, 25.0, True),
        (0.0, 25.0, False),
    ]
    assert (vp["poc"], vp["val"], vp["vah"], vp["total"]) == (11.5, 10.0, 12.0, 150.0)


def test_profile_attached_to_price_series_only_when_on() -> None:
    v = chart_slice(_history(), 3)
    off = lw_chart.build_payload(
        v, [], "gom", titles=_LAYER_TITLE, helps={}, order=LAYERS
    )
    assert "vp" not in off["panes"][0]["series"][0]
    vp = {**lw_chart.volume_profile(v, 4, 0.7), "width": 0.3}
    on = lw_chart.build_payload(
        v, [], "gom", titles=_LAYER_TITLE, helps={}, order=LAYERS, profile=vp
    )
    assert on["panes"][0]["series"][0]["vp"]["width"] == 0.3


# ---------- D149: chạm vào tầng Khối ngoại/Tự doanh → KL mua, bán và % KL phiên ----------
def _mwg_flow() -> pd.DataFrame:
    # MWG (flow_daily, Vietcap, gọi thật 03/12/2026):
    # 01/12: khớp 2.445.249, thỏa thuận 3.025.700; TD mua khớp 693.200, bán khớp 1.425.200, mua thỏa thuận 1.800.000
    # 02/12: khớp 1.930.367, thỏa thuận 3.114.000; TD mua khớp 569.200, bán khớp 1.148.300, không thỏa thuận
    h = _history()
    h["vol_match"] = [1000.0, 2_445_249.0, 1_930_367.0]
    h["vol_deal"] = [0.0, 3_025_700.0, 3_114_000.0]
    h["p_buy_match_vol"] = [np.nan, 693_200.0, 569_200.0]
    h["p_sell_match_vol"] = [np.nan, 1_425_200.0, 1_148_300.0]
    h["p_buy_deal_vol"] = [np.nan, 1_800_000.0, 0.0]
    h["p_sell_deal_vol"] = [np.nan, 0.0, 0.0]
    return h


def test_flow_tip_hand_calculated() -> None:
    h = _mwg_flow()
    d1, d2 = h.loc["2026-10-29"], h.loc["2026-10-30"]
    # 569.200 / 1.930.367 = 29,5% → 29%; 1.148.300 / 1.930.367 = 59,5% → 59%; ròng 569.200 − 1.148.300 = −579.100
    assert lw_chart.flow_tip(d2, "p", False) == (
        "Khớp lệnh: mua 569.200 cp (29% KL khớp) · bán 1.148.300 cp (59%) · ròng -579.100 cp"
    )
    # 693.200 / 2.445.249 = 28,3%; 1.425.200 / 2.445.249 = 58,3%; thỏa thuận 1.800.000 / 3.025.700 = 59,5%
    assert lw_chart.flow_tip(d1, "p", False) == (
        "Khớp lệnh: mua 693.200 cp (28% KL khớp) · bán 1.425.200 cp (58%) · ròng -732.000 cp"
        " · thỏa thuận: mua 1.800.000 cp (59% KL thỏa thuận)"
    )
    # Gồm: mua 693.200 + 1.800.000 = 2.493.200 / (2.445.249 + 3.025.700 = 5.470.949) = 45,6%; bán 26,1%
    assert lw_chart.flow_tip(d1, "p", True) == (
        "Cả phiên (khớp + thỏa thuận): mua 2.493.200 cp (46% KL phiên) · bán 1.425.200 cp (26%)"
        " · ròng +1.068.000 cp"
    )
    # phiên không có số tách (đường A) hoặc không có cột khối ngoại → không ghi
    assert lw_chart.flow_tip(h.loc["2026-10-28"], "p", False) is None
    assert lw_chart.flow_tip(d1, "f", False) is None
    # thỏa thuận cả hai phía (NN↔NN): % ghi từng phía, chữ "KL thỏa thuận" một lần ở cuối
    d1 = d1.copy()
    d1["p_sell_deal_vol"] = 1_800_000.0
    assert lw_chart.flow_tip(d1, "p", False).endswith(
        " · thỏa thuận: mua 1.800.000 cp (59%), bán 1.800.000 cp (59% KL thỏa thuận)"
    )


def test_flow_tips_attached_to_net_series() -> None:
    v = chart_slice(_mwg_flow(), 3)
    for mode in ("loai", "gom"):
        p = lw_chart.build_payload(v, ["Tự doanh"], mode, titles=_LAYER_TITLE, helps={}, order=LAYERS)
        net = next(s for s in p["panes"][1]["series"] if s["options"]["title"] == "Ròng/ngày")
        assert sorted(net["tips"]) == ["2026-10-29", "2026-10-30"]
        assert net["tips"]["2026-10-29"] == lw_chart.flow_tip(v.loc["2026-10-29"], "p", mode == "gom")
    q = lw_chart.build_payload(v, ["Khối ngoại"], "loai", titles=_LAYER_TITLE, helps={}, order=LAYERS)
    assert all("tips" not in s for s in q["panes"][1]["series"])


def test_html_touch_scrolls_page_and_has_reset_button() -> None:
    html = lw_chart.render_html(_payload(["Tự doanh"]), dark=True)
    assert "handleScroll: {vertTouchDrag: false}" in html and "touch-action:pan-y" in html
    assert "home.textContent = 'Ban đầu'" in html and "fitContent" in html
    assert "__TIPBG__" not in html and "__GRID__" not in html and "rgba(19,23,34,0.88)" in html
