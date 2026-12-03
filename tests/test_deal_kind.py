"""Loại giao dịch thỏa thuận theo phiên (D147) — ca tính tay."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from valuation.analysis.deal_kind import PARTS, deal_label, deal_parts

S = pd.Series


def _run(deal, fb, fs, pb, ps, match, min_share=0.10, dom=0.50):
    d = S(deal, dtype=float)
    parts = deal_parts(d, S(fb, dtype=float), S(fs, dtype=float), S(pb, dtype=float), S(ps, dtype=float))
    return parts, deal_label(parts, d, S(match, dtype=float), min_share, dom)


def test_mwg_0212_domestic_dominates() -> None:
    # MWG 02/12/2026 (Vietcap gọi thật 03/12): thỏa thuận 3.114.000; ngoại mua = bán 57.400; tự doanh 0.
    # NN↔NN = min(57.400, 57.400) = 57.400; TN = 3.114.000 − 57.400 = 3.056.600 = 98,2% > 50% → "TN".
    parts, label = _run([3_114_000], [57_400], [57_400], [0], [0], [1_930_367])
    assert parts.loc[0, "NN↔NN"] == 57_400 and parts.loc[0, "TN"] == 3_056_600
    assert parts.loc[0, ["NN mua", "NN bán", "TD↔TD", "TD mua", "TD bán"]].sum() == 0
    assert label.tolist() == ["TN"]


def test_foreign_buy_net_and_mixed_and_threshold() -> None:
    # 0: ngoại mua 800 của trong nước, thỏa thuận 1.000 → NN mua 800 (80%) > 50% → "NN mua".
    # 1: ngoại bán 500, tự doanh mua 300, thỏa thuận 1.000 → NN bán 500, TD mua 300, TN 200; tổng 1.000;
    #    lớn nhất 50% KHÔNG trên 50% → "TT".
    # 2: thỏa thuận 50 < 10% × khớp 1.000 → không ghi chữ (vẫn có phần).
    # 3: không thỏa thuận → không phần, không chữ.
    parts, label = _run(
        [1_000, 1_000, 50, 0], [800, 0, 0, 0], [0, 500, 0, 0], [0, 300, 0, 0], [0, 0, 0, 0],
        [5_000, 5_000, 1_000, 1_000],
    )
    assert parts.loc[0, "NN mua"] == 800 and parts.loc[0, "TN"] == 200
    assert parts.loc[1, ["NN bán", "TD mua", "TN"]].tolist() == [500, 300, 200]
    assert parts.loc[2, "TN"] == 50
    assert parts.loc[3].isna().all()
    assert label.tolist() == ["NN mua", "TT", None, None]


def test_foreign_buys_from_prop_counted_twice_gives_mixed() -> None:
    # Ngoại mua thẳng 1.000 của tự doanh: phần NN mua 1.000 và TD bán 1.000 (cùng một giao dịch), TN 0.
    # Tỷ trọng trên tổng các phần 2.000 → mỗi phần 50% → "TT", không phải "NN mua".
    parts, label = _run([1_000], [1_000], [0], [0], [1_000], [3_000])
    assert parts.loc[0, ["NN mua", "TD bán", "TN"]].tolist() == [1_000, 1_000, 0]
    assert label.tolist() == ["TT"]


def test_missing_prop_counts_as_zero_and_no_match_still_labels() -> None:
    # Tự doanh NULL (mã không có số tự doanh) → 0, phần đó vào TN. KL khớp 0/NaN → vẫn ghi chữ.
    parts, label = _run([600, 600], [0, 0], [400, 0], [np.nan, np.nan], [np.nan, np.nan], [0, np.nan])
    assert parts.loc[0, ["NN bán", "TN"]].tolist() == [400, 200]
    assert label.tolist() == ["NN bán", "TN"]
    assert list(parts.columns) == list(PARTS)


@pytest.mark.parametrize("dom,expected", [(0.50, "TT"), (0.49, "NN↔NN")])
def test_exactly_half_is_not_above_half(dom: float, expected: str) -> None:
    # NN↔NN 500 / 1.000 = đúng 50%: "trên 50%" mới lấy tên → "TT"; ngưỡng 49% → "NN↔NN".
    _, label = _run([1_000], [500], [500], [0], [0], [2_000], dom=dom)
    assert label.tolist() == [expected]
