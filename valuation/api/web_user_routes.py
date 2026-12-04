"""Route tài khoản (lát 5a), danh mục (lát 5b), cảnh báo (lát 5c) và báo cáo AI bản ngắn (lát 7, D116) của web
hợp nhất, mục 13 và 15 của docs/PLAN_WEB_HOP_NHAT.md.

Đây là các route GHI của web mới. Chúng chỉ ghi vào tệp dữ liệu người dùng (`web_user.db`), không đụng DB
định giá, và chỉ nhận yêu cầu gửi từ chính trang web. Tài khoản: chỉ Quản trị ghi. Danh mục: mỗi người
ghi lệnh của mình; Quản trị xem được danh mục của mọi người nhưng không sửa hộ. Mức giá tự đặt: của ai
người đó thấy và sửa, Quản trị cũng không xem.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from valuation.api.web_deps import (
    AdminUser,
    ApprovedUser,
    CurrentUser,
    UserDb,
    same_origin,
)
from valuation.config import load_defaults, settings
from valuation.db.session import get_read_db
from valuation.db.web_user import VAI_QUAN_TRI, WebUser
from valuation.services import (
    web_ai_report,
    web_alerts,
    web_chat,
    web_flow,
    web_portfolio,
    web_users,
    web_valuation,
)

router = APIRouter()

UserId = Annotated[int, Path(ge=1)]


class RoleBody(BaseModel):
    vai: str


def _act(action: Any, *args: Any) -> dict:
    try:
        return action(*args)
    except web_users.UserActionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@router.get("/api/toi")
def toi(user: CurrentUser) -> dict:
    """Tài khoản đang đăng nhập: tên, vai, trạng thái duyệt. Người chờ duyệt hoặc bị khóa cũng gọi được."""
    cfg = load_defaults()["web"]["auth"]
    return {
        **web_users.to_dict(user),
        "che_do": settings.web_auth_mode,
        "dang_xuat": cfg["logout_path"],
        "hoi_canh_bao_giay": load_defaults()["web"]["alerts"]["poll_seconds"],
        "lien_he": load_defaults()["web"]["lien_he"],
    }


@router.get("/api/tai-khoan")
def tai_khoan(admin: AdminUser, udb: UserDb) -> dict:
    """Danh sách tài khoản đã từng mở web, chờ duyệt đứng trước (chỉ Quản trị)."""
    return {"toi": admin.id, "tai_khoan": web_users.list_users(udb)}


@router.post("/api/tai-khoan/{user_id}/duyet", dependencies=[Depends(same_origin)])
def duyet(user_id: UserId, admin: AdminUser, udb: UserDb) -> dict:
    """Duyệt một tài khoản đang chờ, hoặc mở lại tài khoản đã khóa."""
    return _act(web_users.approve, udb, admin, user_id)


@router.post("/api/tai-khoan/{user_id}/khoa", dependencies=[Depends(same_origin)])
def khoa(user_id: UserId, admin: AdminUser, udb: UserDb) -> dict:
    """Khóa một tài khoản: người đó không xem được số liệu nữa."""
    return _act(web_users.block, udb, admin, user_id)


@router.post("/api/tai-khoan/{user_id}/vai", dependencies=[Depends(same_origin)])
def doi_vai(user_id: UserId, body: RoleBody, admin: AdminUser, udb: UserDb) -> dict:
    """Đổi vai giữa Quản trị, Nhân viên và Khách (D150)."""
    return _act(web_users.set_role, udb, admin, user_id, body.vai)


# ---------- Danh mục (lát 5b) ----------
ReadDb = Annotated[Session, Depends(get_read_db)]
OrderId = Annotated[int, Path(ge=1)]
Owner = Annotated[int | None, Query(ge=1)]


class OrderBody(BaseModel):
    loai: str
    ma: str
    chieu: str
    so_luong: int
    gia: float
    ngay: str
    chot_loi: float | None = None
    cat_lo: float | None = None
    ghi_chu: str | None = None
    ma_yeu_cau: str


def _portfolio_call(action: Any, *args: Any) -> Any:
    try:
        return action(*args)
    except web_portfolio.PortfolioError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _owner(user: WebUser, udb: Session, nguoi: int | None) -> WebUser:
    """Danh mục của chính mình, hoặc của người khác nếu là Quản trị (chỉ để xem)."""
    if nguoi is None or nguoi == user.id:
        return user
    if user.vai != VAI_QUAN_TRI:
        raise HTTPException(
            status_code=403, detail="Chỉ Quản trị xem được danh mục của người khác."
        )
    owner = udb.get(WebUser, nguoi)
    if owner is None:
        raise HTTPException(status_code=404, detail="Không có tài khoản này.")
    return owner


@router.get("/api/danh-muc")
def danh_muc(user: ApprovedUser, udb: UserDb, db: ReadDb, nguoi: Owner = None) -> dict:
    """Vị thế, giá vốn bình quân, lãi lỗ theo giá lúc gọi của một danh mục 4 loại."""
    owner = _owner(user, udb, nguoi)
    data = _portfolio_call(web_portfolio.portfolio, udb, db, owner)
    return {**data, "cua_toi": owner.id == user.id}


@router.get("/api/danh-muc/lenh")
def danh_muc_lenh(user: ApprovedUser, udb: UserDb, nguoi: Owner = None) -> dict:
    """Sổ lệnh còn hiệu lực, mới nhất trước."""
    owner = _owner(user, udb, nguoi)
    return {
        "cua_toi": owner.id == user.id,
        "lenh": web_portfolio.list_orders(udb, owner.id),
    }


@router.get("/api/danh-muc/nguoi")
def danh_muc_nguoi(admin: AdminUser, udb: UserDb) -> dict:
    """Danh sách tài khoản kèm số lệnh, để Quản trị chọn danh mục muốn xem."""
    return {"toi": admin.id, "nguoi": web_portfolio.owners(udb)}


@router.post("/api/danh-muc/lenh", dependencies=[Depends(same_origin)])
def them_lenh(body: OrderBody, user: ApprovedUser, udb: UserDb, db: ReadDb) -> dict:
    """Ghi một lệnh mua hoặc bán vào danh mục của chính mình."""
    return _portfolio_call(web_portfolio.add_order, udb, db, user, body.model_dump())


@router.post("/api/danh-muc/lenh/{order_id}/xoa", dependencies=[Depends(same_origin)])
def xoa_lenh(order_id: OrderId, user: ApprovedUser, udb: UserDb) -> dict:
    """Xóa (xóa mềm) một lệnh của chính mình."""
    return _portfolio_call(web_portfolio.delete_order, udb, user, order_id)


# ---------- Cảnh báo (lát 5c) ----------
LevelId = Annotated[int, Path(ge=1)]


class LevelBody(BaseModel):
    ma: str
    chieu: str
    muc: float
    ghi_chu: str | None = None


def _alert_call(action: Any, *args: Any) -> Any:
    try:
        return action(*args)
    except web_alerts.AlertError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@router.get("/api/canh-bao")
def canh_bao(user: ApprovedUser, udb: UserDb) -> dict:
    """Trang Cảnh báo: bất thường đang mua được (chung) và các mức giá của người đang đăng nhập."""
    return web_alerts.page(udb, user)


@router.get("/api/canh-bao/tin")
def canh_bao_tin(user: ApprovedUser, udb: UserDb) -> dict:
    """Tin mới để trình duyệt báo; trình duyệt hỏi mỗi phút, ngoài giờ khớp lệnh không gọi giá."""
    return web_alerts.feed(udb, user)


@router.get("/api/muc-gia")
def muc_gia(user: ApprovedUser, udb: UserDb) -> dict:
    """Các mức giá của chính mình kèm giá bây giờ."""
    return web_alerts.levels(udb, user)


@router.post("/api/muc-gia", dependencies=[Depends(same_origin)])
def them_muc_gia(body: LevelBody, user: ApprovedUser, udb: UserDb) -> dict:
    """Đặt một mức giá để được báo khi giá chạm."""
    return _alert_call(web_alerts.add_level, udb, user, body.model_dump())


@router.post("/api/muc-gia/{level_id}/xoa", dependencies=[Depends(same_origin)])
def xoa_muc_gia(level_id: LevelId, user: ApprovedUser, udb: UserDb) -> dict:
    """Xóa (xóa mềm) một mức giá của chính mình."""
    return _alert_call(web_alerts.delete_level, udb, user, level_id)


# ---------- Báo cáo AI bản ngắn (lát 7, D116) ----------
TickerPath = Annotated[str, Path(pattern="^[A-Za-z0-9]{3,4}$")]


def _stock(ma: str, db: Session) -> str:
    """Mã hợp lệ và có trong bảng `tickers` (cùng điều kiện với các route định giá của web_main)."""
    ticker = web_flow.normalize_ticker(ma)
    if ticker is None:
        raise HTTPException(status_code=422, detail="Mã không hợp lệ.")
    if not web_valuation.known(db, ticker):
        raise HTTPException(status_code=404, detail="Không có mã này trong dữ liệu.")
    return ticker


@router.get("/api/co-phieu/{ma}/bao-cao-ai")
def bao_cao_ai_ngan(
    ma: TickerPath, user: ApprovedUser, udb: UserDb, db: ReadDb
) -> dict:
    """Bản báo cáo AI ngắn đã lưu của mã (nếu có) và số lượt sinh mới người này còn trong ngày."""
    return web_ai_report.status(udb, user, _stock(ma, db))


@router.post("/api/co-phieu/{ma}/bao-cao-ai", dependencies=[Depends(same_origin)])
def sinh_bao_cao_ai(
    ma: TickerPath, user: ApprovedUser, udb: UserDb, db: ReadDb
) -> dict:
    """Sinh bản mới (một lần gọi DeepSeek, trừ một lượt); dữ liệu không đổi thì trả bản cũ, không trừ lượt."""
    try:
        return web_ai_report.generate(db, udb, user, _stock(ma, db))
    except web_ai_report.AiReportError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


# ---------- Góc chat AI "Hỏi Ếch" (lát 7, D120) ----------
class ChatBody(BaseModel):
    cau_hoi: str = Field(
        max_length=2000
    )  # độ dài thật kiểm ở web_chat theo cấu hình; đây chỉ chặn thân quá lớn


@router.get("/api/hoi-ai")
def hoi_ai_trang_thai(user: ApprovedUser, udb: UserDb) -> dict:
    """Số câu còn hỏi được hôm nay và các câu hỏi gợi ý."""
    return web_chat.status(udb, user)


@router.post("/api/hoi-ai", dependencies=[Depends(same_origin)])
def hoi_ai(body: ChatBody, user: ApprovedUser, udb: UserDb) -> dict:
    """Trả lời một câu hỏi bằng số liệu của web (một câu tính một lượt; lỗi và câu ngoài phạm vi không tính)."""
    try:
        return web_chat.ask(udb, user, body.cau_hoi)
    except web_chat.ChatError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


class FeedbackBody(BaseModel):
    id: str = Field(max_length=40)
    danh_gia: str | None = Field(default=None, max_length=8)  # "len" (đúng) / "xuong" (chưa đúng)
    gop_y: str | None = Field(default=None, max_length=2000)  # độ dài thật (500) kiểm ở web_chat.gop_y


@router.post("/api/hoi-ai/gop-y", dependencies=[Depends(same_origin)])
def hoi_ai_gop_y(body: FeedbackBody, user: ApprovedUser) -> dict:
    """D150 việc E: 👍/👎 và góp ý cho một câu trả lời của chính mình; lưu tệp góp ý, không đổi lời dặn của Ếch."""
    try:
        return web_chat.gop_y(user, body.id, body.danh_gia, body.gop_y)
    except web_chat.ChatError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


class ConfirmBody(BaseModel):
    ma: str = Field(max_length=40)
    chon: int | None = Field(default=None, ge=0, le=20)
    dong_y: bool = True


@router.post("/api/hoi-ai/xac-nhan", dependencies=[Depends(same_origin)])
def hoi_ai_xac_nhan(body: ConfirmBody, user: ApprovedUser, udb: UserDb) -> dict:
    """D156: bấm "Xác nhận đặt/xóa" hoặc "Hủy" cho lệnh mức giá Ếch vừa nhắc lại. Chỉ người đã hỏi, dùng một lần,
    ghi qua đúng web_alerts.add_level/delete_level (giới hạn 50 mức, của chính mình). Không tính lượt chat."""
    try:
        return web_chat.xac_nhan_canh_bao(udb, user, body.ma, body.chon, body.dong_y)
    except web_chat.ChatError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


ExportToken = Annotated[str, Path(pattern="^[A-Za-z0-9_-]{8,40}$")]


@router.get("/api/hoi-ai/xuat/{ma}")
def hoi_ai_xuat(
    ma: ExportToken,
    user: ApprovedUser,
    dinh_dang: Annotated[str, Query(pattern="^(csv|xlsx)$")] = "csv",
) -> Response:
    """D150: tải bảng đầy đủ Ếch vừa trả (CSV hoặc Excel, có giờ chốt số). Chỉ Quản trị và Nhân viên; mã tải chỉ
    dùng được bởi chính người đã hỏi, hết hạn sau `web.chat.export_ttl_seconds`."""
    try:
        body, kind, name = web_chat.xuat_tep(user, ma, dinh_dang)
    except web_chat.ChatError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    return Response(
        content=body,
        media_type=kind,
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


# ---------- Sức khoẻ hệ thống (chỉ Quản trị, chỉ đọc — D140) ----------
@router.get("/api/quan-tri/suc-khoe")
def quan_tri_suc_khoe(admin: AdminUser, db: ReadDb) -> dict:
    """Trạng thái tổng hợp cho Quản trị: trạm SSI market-hub, dịch vụ chứng quyền/ETF, lịch job VN100 và vĩ mô."""
    import json
    from pathlib import Path
    from sqlalchemy import text
    from valuation.services import web_cw, web_live, web_market

    try:
        st = web_live._hub("/trang-thai")
        dem = st.get("dem_khung") or {}
        ssi = {
            "ok": bool(st.get("dung_duoc")),
            "nguon": st.get("nguon"),
            "trong_gio": bool(st.get("trong_gio")),
            "so_ma": st.get("so_ma") or 0,
            "so_ma_60s": st.get("so_ma_60s") or 0,
            "giay_tu_tin_cuoi": st.get("giay_tu_tin_cuoi"),
            "ty_le_song": st.get("ty_le_song_trong_gio"),
            "so_lan_noi_lai": st.get("so_lan_noi_lai") or 0,
            "khung_trade": dem.get("trade", 0),
            "khung_market": dem.get("market", 0),
            "khung_room": dem.get("room", 0),
            "chu_de_loi": st.get("chu_de_loi") or {},
        }
    except Exception as exc:  # noqa: BLE001
        ssi = {"ok": False, "loi": str(exc)[:120]}

    try:
        cq = web_cw.fetch("/api/chung-quyen")
        etf = web_cw.fetch("/api/etf")
        cw_svc = {
            "ok": True,
            "cw_so_ma": len(cq.get("cw") or []),
            "cw_lan_quet": cq.get("lan_quet"),
            "etf_so_quy": len((etf.get("quy") or {}).get("dong") or []),
            "etf_luc": etf.get("luc"),
        }
    except Exception as exc:  # noqa: BLE001
        cw_svc = {"ok": False, "loi": str(exc)[:120]}

    try:
        gia_moi = db.execute(text("SELECT MAX(trade_date), COUNT(DISTINCT ticker) FROM prices_daily WHERE trade_date=(SELECT MAX(trade_date) FROM prices_daily)")).fetchone()
        act_moi = db.execute(text("SELECT MAX(trade_date) FROM active_flow_daily")).fetchone()
        p_state = Path("/data/scheduler_state.json")
        lich = json.loads(p_state.read_text(encoding="utf-8")) if p_state.is_file() else {}
        p_rank = Path("/app/.vn100_ranking/status.json")
        rk = json.loads(p_rank.read_text(encoding="utf-8")) if p_rank.is_file() else {}
        vn100_db = {
            "ok": True,
            "gia_den": gia_moi[0] if gia_moi else None,
            "so_ma_gia": gia_moi[1] if gia_moi else 0,
            "chu_dong_den": act_moi[0] if act_moi else None,
            "xep_hang_luc": rk.get("updated_at"),
            "lich_job": lich,
        }
    except Exception as exc:  # noqa: BLE001
        vn100_db = {"ok": False, "loi": str(exc)[:120]}

    try:
        vm = web_market.macro(db)
        ds = vm.get("chi_so") or []
        cu = [x["ten"] for x in ds if x.get("cu")]
        vi_mo = {
            "ok": len(cu) == 0,
            "tong": len(ds),
            "so_cu": len(cu),
            "chi_so_cu": cu,
            "ban_tin_gio": round(vm.get("ban_tin_tuoi_gio") or 0, 1),
        }
    except Exception as exc:  # noqa: BLE001
        vi_mo = {"ok": False, "loi": str(exc)[:120]}

    return {"ssi": ssi, "chung_quyen": cw_svc, "vn100": vn100_db, "vi_mo": vi_mo}
