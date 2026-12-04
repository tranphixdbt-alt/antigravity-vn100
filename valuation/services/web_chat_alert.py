"""D156 — đặt / xóa mức giá cảnh báo ngay trong Hỏi Ếch (Chủ 04/12/2026: "có thể đặt thông báo luôn trong chat").

Luồng hai bước, chat KHÔNG tự ghi:
1. Hiểu ý (`hieu`): câu rõ ràng ("báo tôi khi FPT xuống 45.000", "đặt cảnh báo CVRE2610 lên 600", "báo khi VN30F1M dưới
   1.700", "xóa cảnh báo FPT") hiểu bằng Python, không tốn lượt AI; câu khó hơn do lượt phân loại của Ếch trả `canh_bao`.
2. Đề xuất (`de_xuat`): kiểm mã có trên bảng giá và mức hợp lệ bằng ĐÚNG lớp kiểm của trang Cảnh báo
   (`web_alerts._validate` + dịch vụ chứng quyền `chi_kiem`: mã có trên bảng giá, không lệch quá 10 lần), thêm: cổ phiếu,
   ETF, hợp đồng tương lai không cách giá bây giờ quá `web.chat.alert_max_gap_pct`%; trùng mức đang có; đủ 50 mức.
   Nhắc lại đúng lệnh + giá bây giờ, giữ lệnh chờ ở máy chủ (mã ngẫu nhiên, chỉ người hỏi dùng, hết hạn
   `web.chat.alert_confirm_ttl_seconds`, dùng một lần).
3. Xác nhận (`xac_nhan`, route POST /api/hoi-ai/xac-nhan): chỉ khi người hỏi bấm "Xác nhận đặt"/"Xác nhận xóa" mới gọi
   `web_alerts.add_level` / `delete_level` (cùng hàm route /api/muc-gia: giới hạn 50 mức, chỉ của chính người đó, ghi
   web_audit) cho CHÍNH người đang đăng nhập. Bước bấm không tính lượt chat. Mỗi lần đặt/xóa/hủy ghi 1 dòng nhật ký
   Hỏi Ếch (không email).

Web chỉ báo khi đang mở (lát 5c, người dùng chốt 25/11/2026): chuông, tiếng kêu, thông báo trình duyệt; không Discord.
"""

from __future__ import annotations

import math
import re
import secrets
import threading
import time
import unicodedata
from typing import Any

from sqlalchemy.orm import Session

from valuation.config import load_defaults
from valuation.db.web_user import WebUser
from valuation.services import web_alerts, web_cw

CHI_BAO_KHI_MO = (
    "Web chỉ báo khi đang mở (chuông, tiếng kêu, thông báo của trình duyệt) trong giờ khớp lệnh; "
    "mức chạm lúc không mở web thì không được ghi lại, không gửi Discord."
)
CHIEU_CHU = {"duoi": "xuống tới", "tren": "lên tới"}

_MA_CW = re.compile(r"C[A-Z]{3}\d{4}")
_MA_HD = re.compile(r"VN(?:30|100)F[12][MQ]|41I[12][A-Z0-9]{2}000")
_MA_ETF = re.compile(r"E1VFVN30|FUE[A-Z0-9]{3,8}")
_MA_CP = re.compile(r"[A-Z]{3}")
_TOKEN = re.compile(r"[A-Za-z0-9]{3,12}")
_SO = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:[.\s]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)\s*(k|nghìn|nghin|ngàn|ngan|đồng|dong|điểm|diem|đ)?(?![\w%]|[.,]\d)",
    re.IGNORECASE,
)
_GHI_CHU = re.compile(r"(?:ghi chú|ghi chu|note)\s*[:：]?\s*(.+)$", re.IGNORECASE)

_CHO: dict[str, tuple[int, float, dict]] = {}
_CHO_LOCK = threading.Lock()


class AlertChatError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _cfg() -> dict[str, Any]:
    return dict(load_defaults()["web"]["chat"])


def bo_dau(s: str) -> str:
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower()


def loai_ma(ma: str) -> str:
    if _MA_CW.fullmatch(ma):
        return "cw"
    if _MA_HD.fullmatch(ma):
        return "hd"
    if _MA_ETF.fullmatch(ma):
        return "etf"
    return "cp"


def so_vn(x: float, digits: int = 2) -> str:
    """45000 → "45.000"; 1700.5 → "1.700,5"."""
    s = f"{x:,.{digits}f}".rstrip("0").rstrip(".") if digits else f"{x:,.0f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def don_vi(ma: str) -> str:
    return "điểm" if loai_ma(ma) == "hd" else "đ"


def doc_so(chu: str, dv: str | None) -> float | None:
    """Số kiểu Việt Nam: 45.000 / 1.700,5 / 45,5 / 0,87 / 1858.5 / 45k."""
    s = chu.strip().replace(" ", ".")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", s):
        v = float(s.replace(".", "").replace(",", "."))
    elif "," in s:
        v = float(s.replace(",", "."))
    elif "." in s:
        a, b = s.split(".", 1)
        v = float(a + b) if len(b) == 3 else float(s)
    else:
        v = float(s)
    if dv and bo_dau(dv) in ("k", "nghin", "ngan"):
        v *= 1000
    return v if math.isfinite(v) else None


def chuan_muc(ma: str, muc: float) -> float:
    """Đổi về đơn vị của trang Cảnh báo: cổ phiếu/ETF 45 → 45.000 đ, chứng quyền 0,87 → 870 đ; hợp đồng giữ điểm."""
    k = loai_ma(ma)
    if k in ("cp", "etf") and muc < 1000:
        return round(muc * 1000, 2)
    if k == "cw" and muc < 50:
        return round(muc * 1000, 2)
    return muc


def _tim_ma(text: str, universe: frozenset[str]) -> str | None:
    for tok in _TOKEN.findall(text):
        up = tok.upper()
        hop = (
            _MA_CW.fullmatch(up) or _MA_HD.fullmatch(up) or _MA_ETF.fullmatch(up)
            or (_MA_CP.fullmatch(up) and (tok.isupper() or up in universe))
        )
        if hop:
            return up
    return None


_Y_XOA = re.compile(r"\b(xoa|huy|bo|go)\b.{0,30}\b(canh bao|muc gia|muc canh bao|chuong|thong bao|muc)\b")
_Y_DAT = re.compile(
    r"\b(bao|nhac)( (toi|minh|em|giup|cho toi|cho minh))*( (khi|neu|luc))\b"
    r"|\b(dat|bat|tao|them|cai) (canh bao|chuong|muc gia|muc bao|thong bao)\b"
    r"|\bcanh bao( (toi|minh|em|giup))*( (khi|neu|luc))\b"
)
_KHI = re.compile(r"\b(khi|neu|luc|muc|cham)\b")
_DUOI = re.compile(r"(\b(xuong|duoi|giam|ve|thung|rot|lui)\b|<=?|≤)")
_TREN = re.compile(r"(\b(len|tren|vuot|tang|qua)\b|>=?|≥)")
_NGUOI_KHAC = re.compile(r"@|\b(nguoi khac|tai khoan khac|cho user|cho tai khoan)\b")


def hieu(text: str, universe: frozenset[str]) -> dict | None:
    """Ý đặt/xóa mức giá đọc bằng Python. Không chắc thì None (để Ếch phân loại bằng AI)."""
    t = bo_dau(text)
    if _NGUOI_KHAC.search(t) and (_Y_DAT.search(t) or _Y_XOA.search(t)):
        return {"hanh_dong": "nguoi_khac"}
    ma = _tim_ma(text, universe)
    if _Y_XOA.search(t):
        con = re.sub(re.escape(ma), " ", text, flags=re.IGNORECASE) if ma else text
        m = _SO.search(con)
        muc = doc_so(m.group(1), m.group(2)) if m else None
        return {"hanh_dong": "xoa", "ma": ma, "muc": chuan_muc(ma, muc) if (ma and muc) else muc, "chieu": None}
    if not _Y_DAT.search(t) or not ma:
        return None
    ghi = _GHI_CHU.search(text)
    phan = text[: ghi.start()] if ghi else text
    con = re.sub(re.escape(ma), " ", phan, flags=re.IGNORECASE)
    m = _SO.search(con)
    if not m:
        return None
    muc = doc_so(m.group(1), m.group(2))
    if muc is None:
        return None
    truoc = bo_dau(con[: m.start()])
    d = [x.end() for x in _DUOI.finditer(truoc)]
    u = [x.end() for x in _TREN.finditer(truoc)]
    chieu = "duoi" if d and (not u or max(d) > max(u)) else "tren" if u else None
    if chieu is None and not _KHI.search(truoc):
        return None  # không có chiều, không có "khi/mức": không chắc là lệnh đặt cảnh báo
    return {
        "hanh_dong": "dat",
        "ma": ma,
        "chieu": chieu,
        "muc": chuan_muc(ma, muc),
        "ghi_chu": (ghi.group(1).strip() if ghi else "")[: web_alerts.NOTE_MAX],
    }


def tu_ai(cb: dict) -> dict:
    """Chuẩn hóa ý `canh_bao` do lượt phân loại AI trả (không tin kiểu dữ liệu)."""
    ma = str(cb.get("ma") or "").upper().strip() or None
    try:
        muc = float(cb["muc"]) if cb.get("muc") not in (None, "") else None
    except (TypeError, ValueError):
        muc = None
    if muc is not None and not math.isfinite(muc):
        muc = None
    return {
        "hanh_dong": cb.get("hanh_dong"),
        "ma": ma,
        "chieu": cb.get("chieu") if cb.get("chieu") in web_alerts.SIDES else None,
        "muc": chuan_muc(ma, muc) if (ma and muc) else muc,
        "ghi_chu": re.sub(r"\s+", " ", str(cb.get("ghi_chu") or "")).strip()[: web_alerts.NOTE_MAX],
    }


def _luu(user_id: int, viec: dict) -> str:
    ttl = float(_cfg().get("alert_confirm_ttl_seconds") or 600)
    now = time.monotonic()
    with _CHO_LOCK:
        for k in [k for k, (_, ts, _) in _CHO.items() if now - ts > ttl]:
            _CHO.pop(k, None)
        while len(_CHO) >= 500:
            _CHO.pop(next(iter(_CHO)))
        tok = secrets.token_urlsafe(12)
        _CHO[tok] = (user_id, now, viec)
    return tok


def mo_ta(m: dict) -> str:
    return f"báo khi {m['ma']} {CHIEU_CHU[m['chieu']]} {so_vn(m['muc'])} {don_vi(m['ma'])}"


def _gia_bay_gio(row: dict) -> tuple[float | None, str | None]:
    probe = {"id": 1, "ma": row["ma"], "chieu": row["chieu"], "muc": row["muc"], "ghi_chu": row.get("ghi_chu") or ""}
    try:
        d = web_cw.compute(web_alerts.LEVELS_PATH, {"muc": [probe]})
    except web_cw.CwServiceError:
        return None, None
    m = (d.get("muc") or [{}])[0]
    return m.get("gia"), d.get("luc")


def de_xuat(udb: Session, user: WebUser, y: dict) -> dict:
    """{"tra_loi", "xac_nhan"} khi đặt/xóa được đề xuất; {"tra_loi", "tu_choi": True} khi không (không tính lượt)."""
    hd = y.get("hanh_dong")
    if hd == "nguoi_khac":
        return {"tu_choi": True, "tra_loi": "Ếch chỉ đặt hoặc xóa mức giá cảnh báo cho chính tài khoản của bạn."}
    if hd == "xoa":
        return _de_xuat_xoa(udb, user, y)
    ma, chieu, muc = y.get("ma"), y.get("chieu"), y.get("muc")
    if not ma:
        return {"tu_choi": True, "tra_loi": "Bạn muốn đặt cảnh báo cho mã nào? Ví dụ: \"báo tôi khi FPT xuống 45.000\"."}
    if muc is None:
        return {"tu_choi": True, "tra_loi": f"Bạn muốn báo khi {ma} lên hoặc xuống tới mức giá nào? Ví dụ: \"báo khi {ma} xuống 45.000\"."}
    try:
        row = web_alerts._validate({"ma": ma, "chieu": chieu or "duoi", "muc": muc, "ghi_chu": y.get("ghi_chu")})
    except web_alerts.AlertError as exc:
        return {"tu_choi": True, "tra_loi": f"Ếch chưa đặt được: {exc.detail}"}
    hien = web_alerts._active(udb, user.id)
    toi_da = int(web_alerts._cfg()["max_levels"])
    if chieu is not None:
        trung = next((c for c in hien if (c.ma, c.chieu, c.muc) == (row["ma"], row["chieu"], row["muc"])), None)
        if trung is not None:
            return {"tu_choi": True, "tra_loi": f"Bạn đã có mức này rồi: {mo_ta(row)}. Xem ở chuông → Mức giá tôi đặt."}
    if len(hien) >= toi_da:
        return {"tu_choi": True, "tra_loi": f"Bạn đã đặt đủ {toi_da} mức, hãy xóa bớt mức cũ trước (ví dụ \"xóa cảnh báo {ma}\")."}
    # mã có trên bảng giá, mức không lệch quá 10 lần (nghi sai đơn vị): cùng lớp kiểm của trang Cảnh báo
    probe = {"id": 1, "ma": row["ma"], "chieu": row["chieu"], "muc": row["muc"], "ghi_chu": row["ghi_chu"] or ""}
    try:
        web_cw.compute(web_alerts.LEVELS_PATH, {"muc": [probe], "chi_kiem": True})
    except web_cw.CwServiceError as exc:
        if exc.status >= 500:
            return {"tu_choi": True, "tra_loi": "Ếch chưa kiểm được giá lúc này (dịch vụ giá lỗi), bạn thử lại sau ít phút."}
        detail = exc.detail.removeprefix("mức thứ 1: ")
        return {"tu_choi": True, "tra_loi": f"Ếch chưa đặt được: {detail[:1].upper() + detail[1:]}"}
    gia, luc = _gia_bay_gio(row)
    if chieu is None:
        if not gia:
            return {"tu_choi": True, "tra_loi": f"Bạn muốn báo khi {ma} LÊN tới hay XUỐNG tới {so_vn(row['muc'])} {don_vi(ma)}?"}
        row["chieu"] = "duoi" if row["muc"] < gia else "tren"
        if any((c.ma, c.chieu, c.muc) == (row["ma"], row["chieu"], row["muc"]) for c in hien):
            return {"tu_choi": True, "tra_loi": f"Bạn đã có mức này rồi: {mo_ta(row)}. Xem ở chuông → Mức giá tôi đặt."}
    gap = float(_cfg().get("alert_max_gap_pct") or 50)
    if gia and loai_ma(ma) != "cw" and abs(row["muc"] / gia - 1) * 100 > gap:
        return {
            "tu_choi": True,
            "tra_loi": (
                f"Mức {so_vn(row['muc'])} {don_vi(ma)} cách giá bây giờ của {ma} ({so_vn(gia)} {don_vi(ma)}) "
                f"{so_vn(abs(row['muc'] / gia - 1) * 100, 1)}%, quá {so_vn(gap, 0)}%: kiểm lại mức (cổ phiếu, ETF nhập bằng đồng, "
                "ví dụ 45.000; hợp đồng tương lai nhập điểm)."
            ),
        }
    dong = [f"Ếch hiểu là: **{mo_ta(row)}**" + (f" (ghi chú: {row['ghi_chu']})" if row["ghi_chu"] else "") + "."]
    if gia:
        cach = (row["muc"] / gia - 1) * 100
        dong.append(f"- Giá bây giờ: {so_vn(gia)} {don_vi(ma)}; mức cách giá {'+' if cach >= 0 else '−'}{so_vn(abs(cach), 1)}%"
                    + (f" (số lúc {_gio(luc)})" if luc else "") + ".")
        da = gia <= row["muc"] if row["chieu"] == "duoi" else gia >= row["muc"]
        if da:
            dong.append("- Giá bây giờ đã chạm mức này: chuông sẽ báo ngay ở lượt kiểm kế tiếp trong giờ khớp lệnh.")
    dong.append(f"- Bạn đang có {len(hien)}/{toi_da} mức.")
    dong.append("Bấm **Xác nhận đặt** để lưu, hoặc **Hủy**. " + CHI_BAO_KHI_MO)
    viec = {"hanh_dong": "dat", "muc": [row]}
    tok = _luu(user.id, viec)
    return {
        "tra_loi": "\n".join(dong),
        "xac_nhan": {"ma": tok, "lua_chon": [{"chon": 0, "nhan": "Xác nhận đặt"}], "hanh_dong": "dat"},
        "chi_tiet": {"ma": row["ma"], "chieu": row["chieu"], "muc": row["muc"]},
    }


def _gio(luc: Any) -> str:
    s = str(luc or "")
    m = re.match(r"\d{4}-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", s)
    return f"{m.group(3)}:{m.group(4)} {m.group(2)}/{m.group(1)}" if m else s[:20]


def _de_xuat_xoa(udb: Session, user: WebUser, y: dict) -> dict:
    hien = web_alerts._active(udb, user.id)
    ma, muc = y.get("ma"), y.get("muc")
    chon = [c for c in hien if (not ma or c.ma == ma) and (muc is None or abs(c.muc - muc) < 1e-9)]
    if not chon:
        cua = f" của {ma}" if ma else ""
        muc_chu = f" ở mức {so_vn(muc)}" if muc is not None and ma else ""
        return {"tu_choi": True, "tra_loi": f"Bạn không có mức giá cảnh báo nào{cua}{muc_chu} để xóa."}
    toi_da = 5
    ds = [{"id": c.id, "ma": c.ma, "chieu": c.chieu, "muc": c.muc} for c in chon[:toi_da]]
    dong = [f"Bạn có {len(chon)} mức{' của ' + ma if ma else ''}. Bấm đúng mức muốn xóa (cần xác nhận), hoặc **Hủy**:"]
    dong += [f"- {mo_ta(m)}" for m in ds]
    if len(chon) > toi_da:
        dong.append(f"Còn {len(chon) - toi_da} mức nữa: nói rõ mã và mức để xóa, hoặc xóa ở chuông → Mức giá tôi đặt.")
    tok = _luu(user.id, {"hanh_dong": "xoa", "muc": ds})
    return {
        "tra_loi": "\n".join(dong),
        "xac_nhan": {
            "ma": tok,
            "hanh_dong": "xoa",
            "lua_chon": [{"chon": i, "nhan": f"Xác nhận xóa: {m['ma']} {CHIEU_CHU[m['chieu']]} {so_vn(m['muc'])}"} for i, m in enumerate(ds)],
        },
        "chi_tiet": {"ma": ma, "so_muc": len(ds)},
    }


def xac_nhan(udb: Session, user: WebUser, ma: Any, chon: Any, dong_y: bool) -> dict:
    """Người hỏi bấm nút: thực hiện (hoặc hủy) đúng lệnh đã nhắc lại, cho CHÍNH người đó. Mã chờ dùng một lần."""
    tok = str(ma or "")
    ttl = float(_cfg().get("alert_confirm_ttl_seconds") or 600)
    with _CHO_LOCK:
        hit = _CHO.get(tok)
        if hit is not None and hit[0] == user.id:
            _CHO.pop(tok, None)
    if hit is None or hit[0] != user.id:
        raise AlertChatError(404, "Lệnh này không còn (đã bấm, đã hết hạn hoặc không phải của bạn). Hãy nói lại với Ếch.")
    if time.monotonic() - hit[1] > ttl:
        raise AlertChatError(404, "Lệnh này đã hết hạn, hãy nói lại với Ếch.")
    viec = hit[2]
    hd = viec["hanh_dong"]
    if not dong_y:
        return {"ket_qua": "huy", "hanh_dong": hd, "tra_loi": "Đã hủy, Ếch không " + ("đặt" if hd == "dat" else "xóa") + " gì."}
    try:
        i = int(chon or 0)
        m = viec["muc"][i]
    except (TypeError, ValueError, IndexError) as exc:
        raise AlertChatError(422, "Lựa chọn không hợp lệ.") from exc
    try:
        if hd == "dat":
            out = web_alerts.add_level(udb, user, {"ma": m["ma"], "chieu": m["chieu"], "muc": m["muc"], "ghi_chu": m.get("ghi_chu")})
            chu = (f"Bạn đã có mức này: {mo_ta(m)}." if out.get("da_co") else f"Đã đặt: {mo_ta(m)}.") + (
                " Xem hoặc xóa ở chuông → Mức giá tôi đặt. " + CHI_BAO_KHI_MO
            )
            return {"ket_qua": "da_co" if out.get("da_co") else "da_dat", "hanh_dong": hd, "id_muc": out.get("id"), "muc": m, "tra_loi": chu}
        web_alerts.delete_level(udb, user, int(m["id"]))
        return {"ket_qua": "da_xoa", "hanh_dong": hd, "id_muc": m["id"], "muc": m, "tra_loi": f"Đã xóa: {mo_ta(m)}."}
    except web_alerts.AlertError as exc:
        raise AlertChatError(exc.status, exc.detail) from exc
