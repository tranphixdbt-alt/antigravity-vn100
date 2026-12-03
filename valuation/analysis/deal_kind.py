"""Loại giao dịch thỏa thuận theo phiên và ký hiệu trên cột khối lượng (D147, người dùng duyệt 03/12/2026).

Nguồn (flow_daily, VCI) chỉ cho TỔNG theo phiên: KL thỏa thuận, phần khối ngoại mua/bán, phần tự doanh
mua/bán. Không có từng giao dịch, nên ai mua của ai là SUY RA, chia KL thỏa thuận thành các phần:

- NN↔NN  = min(ngoại mua, ngoại bán)        (nước ngoài với nhau, hay gặp khi hết room)
- NN mua = ngoại mua − NN↔NN                (ngoại mua của bên không phải ngoại)
- NN bán = ngoại bán − NN↔NN
- TD↔TD, TD mua, TD bán: như trên với tự doanh
- TN     = KL thỏa thuận − tổng các phần trên, không âm (trong nước với nhau; C và M không tách được)

Khi ngoại mua thẳng của tự doanh, một giao dịch rơi vào hai phần (NN mua và TD bán) nên tổng các phần có
thể vượt KL thỏa thuận; tỷ trọng vì vậy tính trên TỔNG CÁC PHẦN, không trên KL thỏa thuận.
Ký hiệu = phần lớn nhất nếu chiếm TRÊN `dominant_share` (50%), không thì "TT" (hỗn hợp). Chỉ gắn ký hiệu
khi KL thỏa thuận ≥ `min_match_share` × KL khớp (mặc định 10%) để biểu đồ không dày chữ.
Số tự doanh/ngoại NULL coi là 0 (nhiều mã không có số tự doanh): phần đó rơi vào TN.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PARTS: tuple[str, ...] = ("NN↔NN", "NN mua", "NN bán", "TD↔TD", "TD mua", "TD bán", "TN")
MIXED = "TT"


def deal_parts(
    deal: pd.Series, fb: pd.Series, fs: pd.Series, pb: pd.Series, ps: pd.Series
) -> pd.DataFrame:
    """KL từng phần (cột theo `PARTS`). Phiên không có thỏa thuận (NaN hoặc ≤ 0) → cả dòng NaN."""
    fb, fs, pb, ps = (s.fillna(0.0).clip(lower=0) for s in (fb, fs, pb, ps))
    f_x, p_x = np.minimum(fb, fs), np.minimum(pb, ps)
    out = pd.DataFrame(
        {
            "NN↔NN": f_x,
            "NN mua": fb - f_x,
            "NN bán": fs - f_x,
            "TD↔TD": p_x,
            "TD mua": pb - p_x,
            "TD bán": ps - p_x,
        },
        index=deal.index,
    )
    out["TN"] = (deal - out.sum(axis=1)).clip(lower=0)
    has = deal.notna() & (deal > 0)
    return out.where(has)


def deal_label(
    parts: pd.DataFrame,
    deal: pd.Series,
    match: pd.Series,
    min_match_share: float,
    dominant_share: float,
) -> pd.Series:
    """Ký hiệu từng phiên: tên phần lớn nhất nếu > dominant_share tổng các phần, không thì "TT".

    None khi không có thỏa thuận, hoặc thỏa thuận < min_match_share × KL khớp (KL khớp thiếu/0 thì vẫn gắn).
    """
    total = parts.sum(axis=1, min_count=1)
    top = parts.fillna(-1.0).idxmax(axis=1)
    share = parts.max(axis=1) / total.where(total > 0)
    label = top.where(share > dominant_share, MIXED)
    big = match.isna() | (match <= 0) | (deal >= min_match_share * match)
    keep = deal.notna() & (deal > 0) & total.gt(0) & big
    return label.where(keep).astype(object).where(keep, None)
