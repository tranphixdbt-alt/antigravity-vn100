"""D150 (Chủ chốt 03/12/2026): chuyển mọi tài khoản Nhân viên đang có sang Khách, MỘT lần, có sao lưu trước.

  docker exec btinvest-web python -m valuation.scripts.chuyen_vai_khach --giu <tên đăng nhập> [--giu ...]

1. Sao lưu tệp web_user.db (bản chụp nhất quán bằng sqlite3 backup) vào `sao_luu/truoc-d150-<giờ>.db` cạnh tệp.
2. Đổi vai bằng hàm của app (`web_users.move_staff_to_guest`): Nhân viên → Khách, trừ tài khoản trong --giu; Quản trị
   giữ nguyên; mỗi tài khoản đổi ghi 1 dòng nhật ký `web_audit`; đánh dấu đã chạy để lần sau không hạ vai ai nữa.
3. Chỉ in SỐ LƯỢNG (không in tên, email).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys

from valuation.config import settings
from valuation.db.web_user import session_factory, sqlite_file


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--giu", action="append", default=[], help="tên đăng nhập (hoặc phần trước @ của email) giữ vai Nhân viên")
    a = ap.parse_args(argv)
    path = sqlite_file(settings.web_user_db_url)
    if path is None or not path.is_file():
        print("Không thấy tệp web_user.db (SQLite): dừng, không đổi gì.", file=sys.stderr)
        return 1
    out_dir = path.parent / "sao_luu"
    out_dir.mkdir(parents=True, exist_ok=True)
    backup = out_dir / f"truoc-d150-{dt.datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(path)
    dst = sqlite3.connect(backup)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    chk = sqlite3.connect(backup)
    try:
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        chk.close()
    if ok != "ok":
        print(f"Bản sao lưu lỗi ({ok}): dừng, không đổi gì.", file=sys.stderr)
        return 1
    from valuation.services import web_users

    db = session_factory()()
    try:
        res = web_users.move_staff_to_guest(db, set(a.giu))
    finally:
        db.close()
    print(json.dumps({**res, "sao_luu": str(backup)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
