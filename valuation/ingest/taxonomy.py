"""Ánh xạ chỉ tiêu VCI có version; phần chưa ánh xạ giữ ở cache nguồn."""

from __future__ import annotations

import hashlib
import json
import math
from functools import lru_cache

import pandas as pd

from valuation.config import PROJECT_ROOT


@lru_cache(maxsize=1)
def taxonomy_mapping() -> dict:
    return json.loads(
        (PROJECT_ROOT / "config/financial_taxonomy.json").read_text(encoding="utf-8")
    )


def taxonomy_to_legacy_long(frame: pd.DataFrame, statement: str) -> pd.DataFrame:
    """Không đoán alias từ tên gần giống; chỉ đổi đơn vị tiền đã biết."""
    data = frame.copy()
    if "period" not in data:
        periods = [
            c
            for c in data
            if pd.Series([str(c)]).str.fullmatch(r"\d{4}(?:-Q[1-4])?").iloc[0]
        ]
        data = data.melt(
            id_vars=["id", "unit"],
            value_vars=periods,
            var_name="period",
            value_name="value",
        )
    mapping = taxonomy_mapping()["items"].copy()
    if "IS_NET_INTEREST_INCOME" in set(data["id"]):
        mapping["IS_OPERATING_EXPENSES"] = "general_and_admin_expenses"
    data = data[
        data["id"].isin(mapping) & data["id"].str.startswith(statement + "_")
    ].copy()
    data["line_item"] = data["id"].map(mapping)
    if data.empty:
        raise ValueError("Chưa có ánh xạ đã xác định cho loại BCTC này")
    factor = data["unit"].map(
        {
            "VNĐ": 1.0,
            "VND": 1.0,
            "nghìn đồng": 1000.0,
            "triệu đồng": 1e6,
            "tỷ đồng": 1e9,
        }
    )
    if factor.isna().any():
        raise ValueError("Đơn vị chỉ tiêu taxonomy chưa được hỗ trợ")
    data["value"] = pd.to_numeric(data["value"], errors="raise") * factor
    return data[["line_item", "period", "value"]]


def critical_periods(rows, year_from: int) -> set[tuple[int, int]]:
    """Các kỳ (năm, quý; quý 0 = năm) có ô publication_critical_items từ year_from."""
    critical = set(taxonomy_mapping()["publication_critical_items"])
    return {
        (int(r.fiscal_year), int(r.fiscal_quarter))
        for r in rows
        if r.fiscal_year >= year_from and r.line_item in critical
    }


def source_fingerprint(rows, year_from: int, periods: set[tuple[int, int]]) -> str:
    """sha1 mọi phiên bản (restated hay không) của các ô publication_critical_items từ
    year_from, CHỈ trong các kỳ `periods` đã đối chiếu nguồn. Audit lưu dấu này; số đã đối
    chiếu đổi sau audit → khác dấu → SOURCE_AUDIT_STALE. Kỳ mới nạp sau audit không đổi dấu
    (repo gắn SOURCE_AUDIT_PARTIAL). `rows`: bản ghi FinancialsQuarterly hợp nhất, VND.
    """
    critical = set(taxonomy_mapping()["publication_critical_items"])
    cells = sorted(
        (
            str(r.statement),
            int(r.fiscal_year),
            int(r.fiscal_quarter),
            str(r.line_item),
            int(bool(r.is_restated)),
            repr(float(r.value)) if r.value is not None else "None",
        )
        for r in rows
        if r.fiscal_year >= year_from
        and r.line_item in critical
        and (int(r.fiscal_year), int(r.fiscal_quarter)) in periods
    )
    return hashlib.sha1(repr(cells).encode("utf-8")).hexdigest()


def classify_source_value(existing: float | None, source: float, line_item: str) -> str:
    """Phân loại đối chiếu, tách sai khác số liệu khỏi quy ước dấu/làm tròn."""
    if existing is None:
        return "NO_MATCHING_KEY"
    mapping = taxonomy_mapping()
    if math.isclose(existing, source, rel_tol=1e-12, abs_tol=1):
        return "MATCH"
    compare_existing = existing
    compare_source = source
    if line_item in set(mapping["absolute_comparison_items"]):
        compare_existing = abs(existing)
        compare_source = abs(source)
        if math.isclose(compare_existing, compare_source, rel_tol=1e-12, abs_tol=1):
            return "SIGN_CONVENTION_MATCH"
    if math.isclose(
        compare_existing,
        compare_source,
        rel_tol=mapping["comparison_relative_tolerance"],
        abs_tol=1,
    ):
        return "ROUNDING_MATCH"
    if line_item in set(mapping["publication_critical_items"]):
        return "CRITICAL_CONFLICT"
    return "INFORMATIONAL_CONFLICT"


def fhsc_mapping() -> dict:
    """D130: ánh xạ chỉ tiêu FHSC (mẫu biểu VAS: IS_NET_REVENUE…) → chỉ tiêu VCI đang lưu trong DB, theo mẫu biểu.
    Dựng bằng đối chiếu số FHSC với số VCI đã lưu (xem `fhsc.evidence` trong config), không đoán theo tên."""
    return taxonomy_mapping()["fhsc"]


def fhsc_to_legacy_long(frame: pd.DataFrame, statement: str) -> pd.DataFrame:
    """BCTC dọc FHSC → (line_item, period, value) theo tên chỉ tiêu VCI. Chỉ nhận mẫu biểu đã đối chiếu; mỗi kỳ
    phải có đủ chỉ tiêu bắt buộc của bảng, thiếu là lỗi (để app dùng VCI) — không ghi kỳ thiếu chỉ tiêu chính."""
    cfg = fhsc_mapping()
    template = frame.attrs.get("template")
    items = (cfg["templates"].get(template) or {}).get(statement)
    if not items:
        raise ValueError(f"Mẫu biểu FHSC {template!r} bảng {statement} chưa đối chiếu với VCI")
    # Cùng tên chỉ tiêu VCI có thể ở cả BS và IS (vd minority_interests) → ánh xạ tách theo bảng
    pairs = [(it, m["id"], int(m["sign"])) for it, m in items.items()]
    data = frame[frame["id"].isin({fid for _, fid, _ in pairs})].dropna(subset=["value"])
    factor = data["unit"].map({"VNĐ": 1.0, "VND": 1.0})
    if factor.isna().any():
        raise ValueError(f"Đơn vị BCTC FHSC chưa hỗ trợ: {sorted(set(data.loc[factor.isna(), 'unit']))}")
    data = data.assign(value=pd.to_numeric(data["value"], errors="raise") * factor)
    by_id = data.groupby("id")
    out = []
    for item, fid, sign in pairs:
        if fid in by_id.groups:
            g = by_id.get_group(fid)
            out.append(pd.DataFrame({"line_item": item, "period": g["period"].astype(str), "value": g["value"] * sign}))
    if not out:
        raise ValueError("BCTC FHSC không có chỉ tiêu nào đã ánh xạ")
    df = pd.concat(out, ignore_index=True)
    need = set(cfg["required"].get(template, {}).get(statement, []))
    for period, got in df.groupby("period")["line_item"]:
        lack = need - set(got)
        if lack:
            raise ValueError(f"BCTC FHSC {period} thiếu chỉ tiêu bắt buộc {sorted(lack)}")
    return df
