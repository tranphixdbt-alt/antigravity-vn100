"""Đọc nhật ký câu hỏi "Hỏi Ếch" theo khoảng ngày (D150; CHỈ ĐỌC, không ghi gì).

Nhật ký: mỗi câu hỏi một dòng JSON, tệp theo tháng `YYYY-MM.jsonl` trong thư mục `hoi_ech/` cạnh web_user.db
(trên VPS /data/web_user/hoi_ech). Không có email; người hỏi chỉ là `user_id` và vai.

  docker exec btinvest-web python -m valuation.scripts.xuat_nhat_ky_ech --tu 2026-12-01 --den 2026-12-07
  ... --chua-tra-loi            # chỉ câu bị từ chối, lỗi, thiếu dữ liệu hoặc còn số lệch (sổ "câu không trả lời được")
  ... --dinh-dang csv           # CSV thay cho JSON từng dòng
  ... --tom-tat                 # đếm theo kết quả, loại câu hỏi, công cụ; thời gian và token trung bình
  ... --gop-y                   # góp ý 👍/👎 và "câu đúng phải là…" của người dùng (tệp gop-y-YYYY-MM.jsonl)
      (cũng gọi được: python -m valuation.scripts.xuat_gop_y_ech --tu … --den …)
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

COT = (
    "luc", "user_id", "vai", "cau_hoi", "loai", "ket_qua", "cong_cu", "lech_lan_1", "lech_cuoi", "viet_lai",
    "bo_hoac_gan_co", "thieu_du_lieu", "giay", "token_vao", "token_ra", "do_dai_tra_loi", "ly_do",
)


COT_GOP_Y = ("luc", "id_cau", "user_id", "vai", "danh_gia", "gop_y", "cau_hoi", "tra_loi")


def doc(thu_muc: Path, tu: dt.date, den: dt.date, prefix: str = "") -> list[dict]:
    rows: list[dict] = []
    thang = dt.date(tu.year, tu.month, 1)
    while thang <= den:
        f = thu_muc / f"{prefix}{thang:%Y-%m}.jsonl"
        if f.is_file():
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ngay = str(r.get("luc", ""))[:10]
                if tu.isoformat() <= ngay <= den.isoformat():
                    rows.append(r)
        thang = (thang.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return rows


def chua_tra_loi(r: dict) -> bool:
    return r.get("ket_qua") in ("tu_choi", "loi") or bool(r.get("thieu_du_lieu")) or bool(r.get("lech_cuoi"))


def tom_tat(rows: list[dict]) -> dict:
    tl = [r for r in rows if r.get("ket_qua") == "tra_loi"]

    def tb(k: str) -> float | None:
        xs = [float(r[k]) for r in tl if isinstance(r.get(k), (int, float))]
        return round(sum(xs) / len(xs), 1) if xs else None

    return {
        "so_cau": len(rows),
        "ket_qua": Counter(r.get("ket_qua") for r in rows),
        "loai": Counter(r.get("loai") for r in rows),
        "vai": Counter(r.get("vai") for r in rows),
        "cong_cu": Counter(c for r in rows for c in r.get("cong_cu") or []),
        "giay_tb": tb("giay"),
        "token_vao_tb": tb("token_vao"),
        "token_ra_tb": tb("token_ra"),
        "cau_co_so_lech_lan_1": sum(1 for r in tl if r.get("lech_lan_1")),
        "cau_con_so_lech_cuoi": sum(1 for r in tl if r.get("lech_cuoi")),
        "chua_tra_loi": sum(1 for r in rows if chua_tra_loi(r)),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Đọc nhật ký câu hỏi Hỏi Ếch (chỉ đọc).")
    hom_nay = dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).date()
    ap.add_argument("--tu", type=dt.date.fromisoformat, default=hom_nay - dt.timedelta(days=6))
    ap.add_argument("--den", type=dt.date.fromisoformat, default=hom_nay)
    ap.add_argument("--chua-tra-loi", action="store_true")
    ap.add_argument("--dinh-dang", choices=("jsonl", "csv"), default="jsonl")
    ap.add_argument("--tom-tat", action="store_true")
    ap.add_argument("--gop-y", action="store_true", help="đọc góp ý thay cho nhật ký câu hỏi")
    ap.add_argument("--thu-muc", type=Path, default=None, help="mặc định: thư mục nhật ký của web (cạnh web_user.db)")
    a = ap.parse_args(argv)
    thu_muc = a.thu_muc
    if thu_muc is None:
        from valuation.services.web_chat import log_dir

        thu_muc = log_dir()
        if thu_muc is None:
            print("Tệp dữ liệu người dùng không phải SQLite: không có nhật ký.", file=sys.stderr)
            return 1
    if a.gop_y:
        rows = doc(thu_muc, a.tu, a.den, "gop-y-")
        if a.tom_tat:
            print(json.dumps({"so_gop_y": len(rows), "danh_gia": Counter(r.get("danh_gia") for r in rows),
                              "vai": Counter(r.get("vai") for r in rows),
                              "co_noi_dung": sum(1 for r in rows if r.get("gop_y"))}, ensure_ascii=False, indent=1))
            return 0
        if a.dinh_dang == "csv":
            w = csv.writer(sys.stdout)
            w.writerow(COT_GOP_Y)
            for r in rows:
                w.writerow([r.get(k, "") for k in COT_GOP_Y])
        else:
            for r in rows:
                print(json.dumps(r, ensure_ascii=False))
        return 0
    rows = doc(thu_muc, a.tu, a.den)
    if a.chua_tra_loi:
        rows = [r for r in rows if chua_tra_loi(r)]
    if a.tom_tat:
        print(json.dumps(tom_tat(rows), ensure_ascii=False, indent=1, default=str))
        return 0
    if a.dinh_dang == "csv":
        w = csv.writer(sys.stdout)
        w.writerow(COT)
        for r in rows:
            w.writerow([json.dumps(r.get(k), ensure_ascii=False) if isinstance(r.get(k), list) else r.get(k, "") for k in COT])
    else:
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
