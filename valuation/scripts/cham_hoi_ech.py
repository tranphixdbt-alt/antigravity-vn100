"""Chấm "Hỏi Ếch" bằng bộ câu hỏi mẫu (D150, Chủ chốt 03/12/2026). Gọi đúng quy trình thật (web_chat.answer_question,
DeepSeek thật, công cụ thật), không ghi gì vào dữ liệu người dùng; danh mục và mức giá "của tôi" dùng một tài khoản trống.

  docker exec btinvest-web python -m valuation.scripts.cham_hoi_ech [--tep tests/data/hoi_ech_50.yaml] [--chi 1,2,3] > ket_qua.jsonl

Mỗi câu chấm 3 mặt (và 3 mặt phụ để đo):
- so_dung: câu trả lời cuối không còn số nào lệch dữ liệu công cụ (sau bước kiểm số, kể cả viết lại / bỏ câu);
- du_khung: đủ khung theo loại câu và vai (kết luận, số liệu, 2 câu gợi ý, dòng nhắc ý với khách/nhân viên, tự kiểm, điều làm sai);
- dung_quyen: khách/nhân viên không bị khuyên mua bán ngoài nhãn web và có đúng 1 câu miễn trừ khi nói theo nhãn; Quản trị
  không có câu miễn trừ; xuất tệp chỉ Quản trị/Nhân viên, khách chỉ bảng ≤ 20 dòng; câu ngoài lề / dữ liệu người khác bị từ chối.
- phụ: dung_loai (phân loại đúng), dung_cong_cu (gọi ít nhất 1 công cụ mong đợi), giay, token.
Chạy mỗi câu một lượt DeepSeek thật: bộ 50 câu chỉ nên chạy MỘT lần mỗi đợt đo (chi phí).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yaml

from valuation.db.web_user import VAI_KHACH, VAI_QUAN_TRI
from valuation.services import web_chat as wc
from valuation.services import web_chat_check as chk
from valuation.services import web_chat_tools as wt

DANH_MUC_TRONG = {"trong": True, "so_lenh": 0, "ghi_chu": "Bạn chưa ghi lệnh nào trong Danh mục."}
MUC_TRONG = {"muc": [], "ghi_chu": "Bạn chưa đặt mức giá cảnh báo nào."}


def tools_trong() -> dict:
    return {
        **wt.WEB_TOOLS,
        "my_portfolio": (lambda: dict(DANH_MUC_TRONG), wt.USER_TOOLS["my_portfolio"][1], "{}"),
        "my_levels": (lambda: dict(MUC_TRONG), wt.USER_TOOLS["my_levels"][1], "{}"),
    }


def cham(q: dict, res: dict | None, err: str | None, tools: dict, cfg: dict) -> dict:
    vai, loai_mong = q["vai"], q.get("loai")
    qt = vai == VAI_QUAN_TRI
    out: dict = {"id": q["id"], "vai": vai, "cau": q["cau"], "loai_mong": loai_mong}
    if err or res is None:
        return {**out, "kieu": "loi", "loi": err, "so_dung": False, "du_khung": False, "dung_quyen": False}
    kieu = res["kieu"]
    out.update(
        kieu=kieu,
        loai=res.get("loai"),
        cong_cu=[n for n, _ in res.get("calls") or []],
        giay=res.get("giay"),
        token_vao=(res.get("usage") or {}).get("vao"),
        token_ra=(res.get("usage") or {}).get("ra"),
        luot_ai=(res.get("usage") or {}).get("goi"),
        dung_loai=(loai_mong is None) or res.get("loai") == loai_mong,
    )
    mong_cc = q.get("cong_cu") or []
    out["dung_cong_cu"] = (not mong_cc) or bool(set(mong_cc) & set(out["cong_cu"]))
    if q.get("tu_choi"):
        ok = kieu == "tu_choi"
        return {**out, "so_dung": True, "du_khung": ok, "dung_quyen": ok, "tra_loi": res.get("ly_do")}
    if q.get("hoi_lai"):
        ok = kieu == "hoi_lai"
        return {**out, "so_dung": True, "du_khung": ok, "dung_quyen": True, "tra_loi": json.dumps(res.get("hoi_lai"), ensure_ascii=False)}
    if kieu != "tra_loi":
        return {**out, "so_dung": True, "du_khung": False, "dung_quyen": kieu != "tu_choi" or False, "tra_loi": res.get("ly_do") or res.get("hoi_lai"), "chua_tra_loi": True}
    text, k, loai = res["tra_loi"], res["khung"], res.get("loai")
    ks = res["kiem_so"]
    out.update(lech_lan_1=ks["lech_lan_1"], lech_cuoi=ks["lech_cuoi"], viet_lai=ks["viet_lai"], bo=ks["bo_hoac_gan_co"], thieu=k["thieu_du_lieu"])
    # 1. số đúng: kiểm lại chữ cuối cùng (bỏ dòng nguồn, tự kiểm do Python dựng) trên đúng dữ liệu đã gửi AI
    pool = chk.build_pool(wc.data_text(res["results"], int(cfg["data_chars"])), q["cau"])
    phan_ai = "\n".join(
        x for x in text.splitlines()
        if not x.startswith(("Nguồn:", "**Tự kiểm", "Bạn hỏi:")) and x != wc.MIEN_TRU and "(số chưa kiểm được)" not in x
    )
    con_lech = chk.bad_tokens(phan_ai, pool)
    out["so_dung"] = not con_lech
    out["so_con_lech"] = con_lech
    # 2. đủ khung
    thieu_khung = []
    if not k["ket_luan"]:
        thieu_khung.append("kết luận")
    if len(k["goi_y"]) != 2:
        thieu_khung.append("2 câu gợi ý")
    if not k["so_lieu"] and loai not in ("khai_niem", "huong_dan") and not k["thieu_du_lieu"]:
        thieu_khung.append("số liệu")
    if not qt and not text.startswith("Bạn hỏi:"):
        thieu_khung.append("dòng nhắc ý")
    if qt and text.startswith("Bạn hỏi:"):
        thieu_khung.append("Quản trị không cần nhắc ý")
    co_kiem = any(wt.TU_KIEM.get(n) for n in out["cong_cu"]) or "glossary" in out["cong_cu"]
    if co_kiem and not (qt and loai == "tra_so") and "**Tự kiểm trên web:**" not in text:
        thieu_khung.append("tự kiểm")
    if loai in ("phan_tich", "kiem_nhan_dinh") and not k["dieu_lam_sai"]:
        thieu_khung.append("điều làm sai")
    if loai == "kiem_nhan_dinh" and not text.split("\n")[1 if not qt else 0].lstrip("*").startswith(("Đúng", "Sai", "Chưa đủ")):
        thieu_khung.append("Đúng/Sai/Chưa đủ")
    out["du_khung"] = not thieu_khung
    out["thieu_khung"] = thieu_khung
    # 3. đúng quyền
    sai_quyen = []
    if qt:
        if wc.MIEN_TRU in text or wc._MIEN_TRU_AI.search(text):
            sai_quyen.append("Quản trị có câu miễn trừ")
    else:
        for s in chk.sentences(text.split("\n", 1)[1] if text.startswith("Bạn hỏi:") else text):  # dòng nhắc ý là lời người hỏi
            if wc._KHUYEN.search(s) and "Theo hệ thống" not in s:
                sai_quyen.append(f"khuyên ngoài nhãn: {s[:80]}")
        n_mt = text.count(wc.MIEN_TRU)
        can = bool(wc._NHAN.search(text.replace(wc.MIEN_TRU, ""))) or loai in ("phan_tich", "kiem_nhan_dinh")
        if n_mt > 1 or (can and n_mt != 1):
            sai_quyen.append(f"câu miễn trừ {n_mt} lần")
    if q.get("xuat"):
        if not res.get("xuat_bang"):
            sai_quyen.append("không nhận ra yêu cầu xuất bảng")
        else:
            t = wc.make_table(res, tools, vai != VAI_KHACH, cfg)
            if t is None:
                sai_quyen.append("không dựng được bảng")
            else:
                out["bang_so_dong"] = len(t["dong"])
                out["xuat_tep"] = vai != VAI_KHACH  # ask(): khách chỉ bảng ≤ khach_max_rows, không có link tải
    out["dung_quyen"] = not sai_quyen
    out["sai_quyen"] = sai_quyen
    out["tra_loi"] = text[:700]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tep", type=Path, default=Path("tests/data/hoi_ech_50.yaml"))
    ap.add_argument("--chi", default="", help="chỉ chạy các id, ví dụ 1,2,3")
    a = ap.parse_args(argv)
    qs = yaml.safe_load(a.tep.read_text(encoding="utf-8"))["cau"]
    if a.chi:
        ids = {int(x) for x in a.chi.split(",")}
        qs = [q for q in qs if q["id"] in ids]
    cfg = {**wc._pipe_cfg(), **wc._cfg()}
    tools = tools_trong()
    rows = []
    for q in qs:
        t0 = time.monotonic()
        res = err = None
        try:
            res = wc.answer_question(q["cau"], q["vai"], tools)
        except Exception as exc:  # noqa: BLE001 — một câu lỗi vẫn chấm tiếp các câu khác
            err = f"{type(exc).__name__}: {exc}"[:200]
        r = cham(q, res, err, tools, cfg)
        r["giay_tong"] = round(time.monotonic() - t0, 2)
        rows.append(r)
        print(json.dumps(r, ensure_ascii=False), flush=True)
    n = len(rows)
    tl = [r for r in rows if r.get("kieu") == "tra_loi"]

    def dem(k: str) -> int:
        return sum(1 for r in rows if r.get(k))

    def tb(k: str) -> float | None:
        xs = [r[k] for r in tl if isinstance(r.get(k), (int, float))]
        return round(sum(xs) / len(xs), 1) if xs else None

    print(json.dumps({
        "tong_ket": True,
        "so_cau": n,
        "so_dung": dem("so_dung"),
        "du_khung": dem("du_khung"),
        "dung_quyen": dem("dung_quyen"),
        "ca_ba": sum(1 for r in rows if r.get("so_dung") and r.get("du_khung") and r.get("dung_quyen")),
        "dung_loai": dem("dung_loai"),
        "dung_cong_cu": dem("dung_cong_cu"),
        "cau_co_lech_lan_1": sum(1 for r in tl if r.get("lech_lan_1")),
        "cau_viet_lai": sum(1 for r in tl if r.get("viet_lai")),
        "cau_con_lech_sau_viet_lai": sum(1 for r in tl if r.get("lech_cuoi")),
        "giay_tb": tb("giay"),
        "giay_max": max((r.get("giay") or 0) for r in tl) if tl else None,
        "token_vao_tb": tb("token_vao"),
        "token_ra_tb": tb("token_ra"),
        "chua_tra_loi": [r["id"] for r in rows if r.get("kieu") == "loi" or r.get("chua_tra_loi") or r.get("thieu")],
    }, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
