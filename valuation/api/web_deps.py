"""Điều kiện dùng chung cho các route của web hợp nhất (lát 5a): ai đang gọi, đã được duyệt chưa, có phải
Quản trị không, và yêu cầu ghi có gửi từ chính trang web không."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from valuation.db.web_user import DA_DUYET, KHOA, VAI_QUAN_TRI, WebUser, get_user_db
from valuation.config import load_defaults, settings
from valuation.services import web_auth, web_users

UserDb = Annotated[Session, Depends(get_user_db)]


def current_user(request: Request, udb: UserDb) -> WebUser:
    """Người đang đăng nhập (tạo dòng `web_users` ở lần đầu thấy). Chưa đăng nhập: 401."""
    try:
        identity = web_auth.resolve(request)
    except web_auth.AuthError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    return web_users.ensure_user(udb, identity)


CurrentUser = Annotated[WebUser, Depends(current_user)]


def require_approved(user: CurrentUser) -> WebUser:
    """Chỉ tài khoản đã duyệt mới xem được số liệu."""
    if user.trang_thai != DA_DUYET:
        detail = (
            "Tài khoản đã bị khóa."
            if user.trang_thai == KHOA
            else "Tài khoản đang chờ Quản trị duyệt."
        )
        raise HTTPException(status_code=403, detail=detail)
    return user


ApprovedUser = Annotated[WebUser, Depends(require_approved)]


def require_admin(user: ApprovedUser) -> WebUser:
    if user.vai != VAI_QUAN_TRI:
        raise HTTPException(status_code=403, detail="Chỉ Quản trị làm được việc này.")
    return user


AdminUser = Annotated[WebUser, Depends(require_admin)]


def same_origin(request: Request) -> None:
    """Chặn trang web khác tự gửi yêu cầu ghi thay người dùng (CSRF): `Origin` (hoặc `Referer`) phải trùng
    tên miền đang truy cập, và thân yêu cầu phải là JSON (form của trang lạ không gửi được kiểu này).
    """
    source = request.headers.get("origin") or request.headers.get("referer") or ""
    host = request.headers.get("host") or ""
    if not host or urlsplit(source).netloc != host:
        raise HTTPException(status_code=403, detail="Yêu cầu không gửi từ trang này.")
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="Yêu cầu ghi phải gửi dạng JSON.")


def _ds(text: str) -> set[str]:
    return {k.strip().lower() for k in (text or "").split(",") if k.strip()}


def ssi_allowed(identity: web_auth.Identity, user: WebUser) -> bool:
    """D133: giá SSI chỉ cho tài khoản của Chủ và đội (Chủ 30/11/2026, chờ điều khoản phân phối dữ liệu SSI):
    vai ADMIN ở web crypto (`web.live.ssi_roles`), hoặc email/tên đăng nhập trong WEB_ADMIN_EMAILS hay WEB_SSI_EMAILS.
    Danh sách email chỉ nằm trong biến môi trường, không ghi vào mã."""
    roles = {str(r).upper() for r in load_defaults()["web"]["live"].get("ssi_roles") or []}
    if "*" in roles:  # D134 (Chủ 30/11/2026: "Tất cả tk đều thấy được"): mọi tài khoản đã duyệt
        return True
    if identity.role and identity.role.upper() in roles:
        return True
    names = _ds(settings.web_ssi_emails) | _ds(settings.web_admin_emails)
    keys = {x.lower() for x in (identity.email, identity.username, user.email, user.username) if x}
    return bool(names & keys)


def ssi_viewer(request: Request, user: ApprovedUser) -> bool:
    """Người đang xem có được thấy giá SSI không (người được duyệt; nhận diện lấy lại từ bộ nhớ của web_auth)."""
    try:
        identity = web_auth.resolve(request)
    except web_auth.AuthError:
        return False
    return ssi_allowed(identity, user)


SsiViewer = Annotated[bool, Depends(ssi_viewer)]
