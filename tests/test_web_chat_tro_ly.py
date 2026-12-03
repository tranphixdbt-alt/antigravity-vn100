"""D150: Hỏi Ếch thành "trợ lý dữ liệu" (Chủ chốt 03/12/2026).

Kiểm: kiểm số tự động (ca tính tay), quy trình 2 lượt AI với DeepSeek giả (viết lại khi lệch số, bỏ câu vẫn lệch, cách nói
theo vai, hỏi lại, từ chối), vai Khách (mặc định, chuyển vai một lần có giữ tài khoản đội), quyền xuất tệp, công cụ của
chính người hỏi, dòng tiền theo cửa sổ (tính tay), khối Canh thị trường, nhật ký mọi câu hỏi và góp ý. Không mở mạng.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

import valuation.services.assistant as a
from tests.test_web_auth import ORIGIN, client, coin_env
from tests.test_web_portfolio import vao
from valuation.db import web_user as wu
from valuation.scripts import xuat_nhat_ky_ech as xn
from valuation.services import web_chat as wc
from valuation.services import web_chat_check as chk
from valuation.services import web_chat_tools as t
from valuation.services import web_cw, web_users

HOM_NAY = dt.date(2026, 12, 3)
U = frozenset({"FPT", "VIC", "MBB", "VRE"})


# ---------- kiểm số (tính tay) ----------


def _pool(data: dict, question: str = "") -> chk.Pool:
    return chk.build_pool(json.dumps(data, ensure_ascii=False), question, HOM_NAY)


def test_kiem_so_lam_tron_don_vi_va_ngay_gio():
    p = _pool(
        {"gia": 24248.6, "lech": -0.458, "rong_ty": -6616.3, "tien": 1234000000, "luc": "2026-12-03T13:05:26", "chu": "Rẻ 46,4%"},
        "FPT 20 phiên",
    )
    ok = "Giá 24.250 đ lúc 13:05 ngày 03/12/2026, lệch −45,8%, ngoại bán ròng 6.616 tỷ, tiền 1,2 tỷ, rẻ 46,4%, 20 phiên."
    assert chk.bad_tokens(ok, p) == []
    # 24.300 lệch 0,2% (> 0,15%); 77,7% và 17/11 không có; 14:10 không có
    assert chk.bad_tokens("Giá 24.300 đ, tăng 77,7% từ 17/11 lúc 14:10.", p) == ["17/11", "14:10", "24.300", "77,7"]
    # tên có số (VN30, RSI14, mã chứng quyền) và số đếm nhỏ không kèm đơn vị tiền/% không kiểm
    assert chk.bad_tokens("VN30 RSI14 CVRE2609 T2–T6 có 3 mã, 4 tiêu chí.", p) == []
    kept, n = chk.drop_bad_sentences("Giá 24.250 đ. Mục tiêu 31.500 đ.", p)
    assert kept == "Giá 24.250 đ." and n == 1


# ---------- quy trình với DeepSeek giả ----------


@pytest.fixture
def ds(monkeypatch):
    """DeepSeek giả: trả lần lượt các JSON trong `kich_ban`, ghi lại lời dặn và lời nhắc."""
    st: dict = {"kich_ban": [], "goi": []}

    def fake(prompt, system, max_tokens, temperature, json_mode):
        st["goi"].append({"prompt": prompt, "system": system})
        return json.dumps(st["kich_ban"].pop(0), ensure_ascii=False), {"prompt_tokens": 100, "completion_tokens": 10}

    monkeypatch.setattr(wc, "_deepseek", fake)
    monkeypatch.setattr(wc.assistant, "sectors", lambda: ["Ngân hàng"])
    monkeypatch.setattr(wc.assistant, "_today", lambda: HOM_NAY)
    return st


TOOLS = {
    "so": (
        lambda: {"gia": 24248.6, "luc": "2026-12-03T13:05:26", "nhan_he_thong": "MUA", "tu_doanh_ty": 165.4},
        "số thử",
        "{}",
    ),
    "glossary": t.WEB_TOOLS["glossary"],
}
PLAN = {"loai": "tra_so", "y": "Giá thử", "calls": [{"tool": "so", "args": {}}]}


def ans(**kw):
    base = {"ket_luan": "Giá 24.250 đ.", "so_lieu": ["Giá 24.250 đ lúc 13:05"], "giai_thich": "", "dieu_lam_sai": "", "goi_y": ["Hỏi 1?", "Hỏi 2?"]}
    return {**base, **kw}


def test_so_lech_thi_viet_lai_mot_lan(ds):
    ds["kich_ban"] = [PLAN, ans(so_lieu=["Giá 24.250 đ", "Mục tiêu 31.500 đ"]), ans()]
    r = wc.answer_question("giá?", "khach", TOOLS, U, HOM_NAY)
    assert r["kiem_so"] == {"lech_lan_1": 1, "khuyen_lan_1": 0, "viet_lai": True, "lech_cuoi": 0, "bo_hoac_gan_co": 0}
    assert "31.500" in ds["goi"][2]["prompt"] and "KHÔNG có trong DỮ LIỆU" in ds["goi"][2]["prompt"]
    assert "31.500" not in r["tra_loi"] and r["tra_loi"].startswith("Bạn hỏi: Giá thử\n**Giá 24.250 đ.**")
    assert "Nguồn: so, 13:05:26 03/12/2026." in r["tra_loi"] and r["usage"] == {"goi": 3, "vao": 300, "ra": 30}


def test_van_lech_thi_bo_cau_hoac_gan_co(ds):
    sai = ans(ket_luan="Giá lên 31.500 đ.", so_lieu=["Giá 24.250 đ", "Đỉnh 99.000 đ"], giai_thich="Tăng 12,3%. Giá đang ổn.")
    ds["kich_ban"] = [PLAN, sai, sai]
    r = wc.answer_question("giá?", "khach", TOOLS, U, HOM_NAY)
    k = r["khung"]
    assert r["kiem_so"]["lech_cuoi"] == 3 and r["kiem_so"]["bo_hoac_gan_co"] == 3  # 31.500, 99.000, 12,3%
    assert k["so_lieu"] == ["Giá 24.250 đ"] and k["giai_thich"] == "Giá đang ổn."
    assert k["ket_luan"] == "Giá lên 31.500 đ. (số chưa kiểm được)"


def test_khach_chi_noi_theo_nhan_web_va_mot_cau_mien_tru(ds):
    khuyen = ans(ket_luan="Bạn nên mua FPT ngay.", so_lieu=["Theo hệ thống: MUA"])
    ds["kich_ban"] = [PLAN, khuyen, khuyen]
    r = wc.answer_question("có nên mua?", "khach", TOOLS, U, HOM_NAY)
    assert "không phải Quản trị" in ds["goi"][2]["prompt"]
    assert "nên mua" not in r["tra_loi"] and "Ếch chỉ nêu số và nhãn của web" in r["tra_loi"]
    assert r["tra_loi"].count(wc.MIEN_TRU) == 1 and r["tra_loi"].endswith(wc.MIEN_TRU)
    assert "KHÔNG tự kết luận nên mua" in ds["goi"][1]["system"]


def test_quan_tri_noi_thang_khong_mien_tru_khong_nhac_y(ds):
    ds["kich_ban"] = [
        {**PLAN, "loai": "phan_tich"},
        ans(ket_luan="Nên mua thử FPT. Đây không phải khuyến nghị đầu tư.", dieu_lam_sai="Mất mốc 24.250 đ thì sai."),
    ]
    r = wc.answer_question("FPT thế nào?", "quan_tri", TOOLS, U, HOM_NAY)
    assert r["kiem_so"]["viet_lai"] is False  # Quản trị được nói thẳng
    assert r["tra_loi"].startswith("**Nên mua thử FPT.")
    assert "Bạn hỏi" not in r["tra_loi"] and wc.MIEN_TRU not in r["tra_loi"] and "khuyến nghị" not in r["tra_loi"]
    assert "**Điều làm nhận định sai:** Mất mốc 24.250 đ thì sai." in r["tra_loi"]
    assert "Trả lời THẲNG" in ds["goi"][1]["system"]


def test_kiem_nhan_dinh_mo_dau_dung_sai(ds):
    ds["kich_ban"] = [{**PLAN, "loai": "kiem_nhan_dinh"}, ans(ket_luan="tự doanh mua ròng 165,4 tỷ.", danh_gia="sai")]
    r = wc.answer_question("Tự doanh bán ròng phải không?", "nhan_vien", TOOLS, U, HOM_NAY)
    assert "**Sai: tự doanh mua ròng 165,4 tỷ.**" in r["tra_loi"]


def test_mo_ho_thi_hoi_lai_ngoai_le_thi_tu_choi(ds):
    ds["kich_ban"] = [{"loai": "tra_so", "y": "giá", "mo_ho": {"cau_hoi": "Giá của mã nào?", "lua_chon": ["Giá FPT?", "Giá VIC?"]}, "calls": []}]
    r = wc.answer_question("giá bao nhiêu", "khach", TOOLS, U, HOM_NAY)
    assert r["kieu"] == "hoi_lai" and r["hoi_lai"]["lua_chon"] == ["Giá FPT?", "Giá VIC?"] and len(ds["goi"]) == 1
    ds["kich_ban"] = [{"loai": "tra_so", "y": "code", "calls": [], "unsupported": "viết code", "goi_y_gan": "Thị trường hôm nay?"}]
    r = wc.answer_question("viết code", "khach", TOOLS, U, HOM_NAY)
    assert r["kieu"] == "tu_choi" and r["ly_do"] == "viết code" and r["goi_y_gan"] == "Thị trường hôm nay?"


def test_khai_niem_tu_them_tu_dien_cua_web(ds):
    ds["kich_ban"] = [{"loai": "khai_niem", "y": "IV là gì", "calls": []}, ans(ket_luan="IV là mức dao động kỳ vọng.", so_lieu=[])]
    r = wc.answer_question("IV là gì?", "khach", TOOLS, U, HOM_NAY)
    assert [n for n, _ in r["calls"]] == ["glossary"] and "tờ chứng quyền: tiêu chí IV − HV" in r["tra_loi"]


# ---------- công cụ, bảng (tính tay) ----------


def test_tu_dien_va_tham_so_cong_cu_moi():
    assert t.tool_glossary("hòa vốn là gì")["giai_thich"][0]["tu"] == "hòa vốn"
    assert t.tool_glossary("xyz")["cac_tu_co_san"]
    cfg = {**a._cfg(), "max_calls": 4}
    tools = {**t.WEB_TOOLS, "my_portfolio": (lambda: {}, "", "{}")}
    plan = {"calls": [
        {"tool": "money_flow", "args": {"sessions": 999, "ticker": "vic", "che_do": "gom"}},
        {"tool": "my_portfolio", "args": {"user_id": 2}},  # không nhận tham số: luôn là người đang hỏi
        {"tool": "price_reason", "args": {"ticker": "ZZZ"}},
        {"tool": "cw_detail_now", "args": {"code": "cvre2610"}},
    ]}
    calls, notes = t.validate_web(plan, U, cfg, tools)
    assert calls == [
        ("money_flow", {"sessions": 60, "che_do": "gom", "top": 5, "ticker": "VIC", "sector": None}),
        ("my_portfolio", {}),
        ("cw_detail_now", {"code": "CVRE2610"}),
    ] and any("ZZZ" in n for n in notes)


def _res():
    """2 mã, 3 phiên; phiên 03/12 chưa có số tự doanh. A: ngoại 10, 20, 30 tỷ; tự doanh 1, 2, — tỷ. B: −5, −5, −40; 3, −8, —."""
    ty = 1e9
    def s(f, p):
        return {"date": ["2026-12-01", "2026-12-02", "2026-12-03"], "close": [10, 11, 12], "gtgd": [100 * ty] * 3,
                "volume": [1, 1, 1], "f": f, "p": p, "f_gom": f, "p_gom": p}
    return {
        "meta": {"window": 20},
        "tickers": {
            "A": {"sector": "Ngân hàng", "series": s([10 * ty, 20 * ty, 30 * ty], [1 * ty, 2 * ty, None]),
                  "flows": {"5": {"loai": {"f": 60 * ty, "p": 3 * ty}}}},
            "B": {"sector": "Thép", "series": s([-5 * ty, -5 * ty, -40 * ty], [3 * ty, -8 * ty, None]),
                  "flows": {"5": {"loai": {"f": -50 * ty, "p": -5 * ty}}}},
        },
        "modes": {"loai": {"totals": {"5": {"f": 10 * ty, "p": -2 * ty, "p_n": 2, "gtgd": 600 * ty, "p_cov": 0.9}}}},
    }


def test_dong_tien_mot_phien_lay_phien_co_tu_doanh_tinh_tay():
    d = t.flow_window_view(_res(), 1, "loai", 5, "A", None)
    ro = d["ca_ro_vn100"]
    # phiên 02/12: ngoại 20 − 5 = 15; tự doanh 2 − 8 = −6; trong nước −(15 − 6) = −9
    assert (ro["tu_ngay"], ro["ngoai_ty"], ro["tu_doanh_ty"], ro["trong_nuoc_ty"]) == ("2026-12-02", 15.0, -6.0, -9.0)
    moi = d["khoi_ngoai_phien_moi_hon_chua_co_tu_doanh"]
    assert moi["ngay"] == ["2026-12-03"] and moi["ngoai_ty"] == -10.0  # 30 − 40
    assert d["tu_doanh_mua_rong_nhieu"] == [{"ma": "A", "nganh": "Ngân hàng", "tu_doanh_ty": 2.0}]
    assert d["tu_doanh_ban_rong_nhieu"] == [{"ma": "B", "nganh": "Thép", "tu_doanh_ty": -8.0}]
    assert d["ma"]["tung_phien"][-1]["ngay"] == "2026-12-03" and d["ma"]["tung_phien"][-1]["tu_doanh_ty"] is None


def test_dong_tien_cua_so_chuan_dung_so_cua_tab():
    d = t.flow_window_view(_res(), 5, "loai", 5, None, None)
    ro = d["ca_ro_vn100"]
    assert (ro["ngoai_ty"], ro["tu_doanh_ty"], ro["trong_nuoc_ty"], ro["tu_doanh_phu_gtgd_pct"]) == (10.0, -2.0, -8.0, 90.0)
    assert d["tu_doanh_mua_rong_nhieu"][0] == {"ma": "A", "nganh": "Ngân hàng", "tu_doanh_ty": 3.0}


def test_canh_thi_truong_cung_bo_loc_trang_chu():
    c = {"luc_gia": "2026-12-03T10:00:00", "ngoai_gio": False, "nguong": {"cw_hoa_von_toi_da_pct": 20},
         "cw": [{"ma": "CA", "lech": -0.458, "hoa_von": 12.0}], "giam_manh": [],
         "hd": [{"ma": "41I1G1000", "bi_danh": "VN30F1M", "tin_hieu": "dat", "gia": 1800, "S": 1790, "hop_ly": 1795, "lech": 5},
                {"ma": "X", "tin_hieu": None}]}
    q = {"co": True, "luc": "2026-12-03T10:00:01", "truc_tiep": True, "cw": [{"ma": "CB", "nhom": "NÊN XEM XÉT"}, {"ma": "CC", "nhom": "THEO DÕI"}]}
    e = {"co": True, "luc_truc_tiep": "2026-12-03T10:00:02", "chiet_khau": {"dong": [{"Mã": "E1", "Đạt": True}, {"Mã": "E2", "Đạt": False}]}}
    ps = {"luc": "2026-12-03T10:00:03", "nhom": [{"hop_dong": [{"ma": "VN30F1M", "basis": 10.0, "con_ngay": 15}]}]}
    v = t.market_watch_view(c, q, e, ps)
    assert v["canh_bao_chung_quyen"]["re_bat_thuong"][0]["lech_pct"] == -45.8
    assert [x["ma"] for x in v["chung_quyen_nen_xem_xet"]["dong"]] == ["CB"]
    assert [x["Mã"] for x in v["etf_mua_duoc_duoi_nav"]["dong"]] == ["E1"]
    assert v["phai_sinh_dat_re"]["dong"][0] | {} == {**v["phai_sinh_dat_re"]["dong"][0], "hop_dong": "VN30F1M", "ket_qua": "Đắt", "basis": 10.0, "con_ngay": 15}


def test_bang_lon_nhat_cua_ket_qua():
    tb = t.table_of("cw_now", {"lan_quet": "x", "cw": [{"ma": "C1", "gia": 1, "x": [1]}, {"ma": "C2", "gia": 2}]})
    assert tb["cot"] == ["ma", "gia"] and tb["dong"] == [["C1", 1], ["C2", 2]]
    assert t.luc_chot({"luc": "2026-12-03T13:05:26"}) == "13:05:26 03/12/2026"


# ---------- vai, quyền, xuất tệp, nhật ký, góp ý (qua đường API thật) ----------


@pytest.fixture
def env(tmp_path, monkeypatch):
    yield from coin_env(tmp_path, monkeypatch)


@pytest.fixture
def hoi_that(monkeypatch, tmp_path):
    """Quy trình giả trả một bảng 30 dòng (để kiểm bảng ngắn ≤ 20 dòng và xuất tệp)."""
    rows = [{"ma": f"C{i:02d}", "gia": 100 + i} for i in range(30)]
    tools_seen = {}

    def answer(text, vai, tools, universe=None, today=None):
        tools_seen["t"] = tools
        return {
            "kieu": "tra_loi", "loai": "tra_so", "y": text, "tra_loi": "Bảng chứng quyền.",
            "khung": {"goi_y": ["a?", "b?"]}, "calls": [("cw_now", {"top": 20})],
            "results": [{"cong_cu": "cw_now", "args": {"top": 20}, "nguon": "tab Chứng quyền", "luc_chot": "10:00:00 03/12/2026",
                         "du_lieu": {"luc": "2026-12-03T10:00:00", "cw": rows[:20]}}],
            "notes": [], "xuat_bang": True,
            "kiem_so": {"lech_lan_1": 0, "lech_cuoi": 0, "viet_lai": False, "bo_hoac_gan_co": 0}, "usage": {"goi": 2}, "giay": 2.0,
        }

    def cw_now(underlying=None, group=None, sort=None, top=10):
        return {"luc": "2026-12-03T10:00:00", "cw": rows[:top]}

    monkeypatch.setattr(wc, "answer_question", answer)
    monkeypatch.setattr(wc.assistant, "vn100", lambda: U)
    monkeypatch.setattr(wc, "log_dir", lambda: tmp_path / "hoi_ech")
    monkeypatch.setitem(t.WEB_TOOLS, "cw_now", (cw_now, "", "{}"))
    return {"dir": tmp_path / "hoi_ech", "tools": tools_seen}


def _vai(sep, uid, vai):
    return sep.post(f"/api/tai-khoan/{uid}/vai", json={"vai": vai}, headers=ORIGIN)


def test_khach_mac_dinh_doi_ba_vai(env):
    an = vao(env, "t-an")
    toi = an.get("/api/toi").json()
    assert toi["vai"] == "khach" and toi["ten_vai"] == "Khách"
    sep = client("t-sep")
    assert _vai(sep, toi["id"], "nhan_vien").json()["vai"] == "nhan_vien"
    assert _vai(sep, toi["id"], "khach").json()["ten_vai"] == "Khách"
    assert _vai(sep, toi["id"], "giam_doc").status_code == 422


def test_chuyen_nhan_vien_sang_khach_mot_lan(env):
    sep = client("t-sep")
    sep.get("/api/toi")
    ids = {}
    for tk in ("t-an", "t-binh"):
        ids[tk] = vao(env, tk).get("/api/toi").json()["id"]
        _vai(sep, ids[tk], "nhan_vien")
    with env["db"]() as db:
        res = web_users.move_staff_to_guest(db, {"binh"})
        assert res == {"da_chuyen": 1, "giu_nhan_vien": 1, "quan_tri": 1, "da_chay_truoc": 0}
        assert db.get(wu.WebUser, ids["t-an"]).vai == "khach" and db.get(wu.WebUser, ids["t-binh"]).vai == "nhan_vien"
        assert db.get(wu.WebUser, 1).vai == "quan_tri"
        row = db.query(wu.WebAudit).filter_by(viec="doi_vai", user_id=None).one()
        assert json.loads(row.chi_tiet)["sau"] == "khach"
    _vai(sep, ids["t-an"], "nhan_vien")  # Chủ nâng lên Nhân viên sau đó: chạy lại không hạ vai nữa
    with env["db"]() as db:
        assert web_users.move_staff_to_guest(db, set())["da_chay_truoc"] == 1
        assert db.get(wu.WebUser, ids["t-an"]).vai == "nhan_vien"


def test_xuat_tep_chi_nhan_vien_quan_tri_khach_xem_bang_ngan(env, hoi_that):
    an = vao(env, "t-an")
    d = an.post("/api/hoi-ai", json={"cau_hoi": "xuất bảng chứng quyền"}, headers=ORIGIN).json()
    assert d["xuat"] is None and d["xuat_chan"] == wc.CHAN_XUAT
    assert len(d["bang"]["dong"]) == 20 and d["bang"]["tong"] == 20 and d["bang"]["luc"] == "10:00:00 03/12/2026"
    sep = client("t-sep")
    _vai(sep, an.get("/api/toi").json()["id"], "nhan_vien")
    d = an.post("/api/hoi-ai", json={"cau_hoi": "xuất bảng chứng quyền"}, headers=ORIGIN).json()
    assert d["xuat"]["so_dong"] == 30 and d["xuat_chan"] is None  # bảng đầy đủ: chạy lại công cụ với trần xuất tệp
    r = an.get(d["xuat"]["csv"])
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    assert "Giờ chốt số,10:00:00 03/12/2026" in text and "C29,129" in text
    x = an.get(d["xuat"]["xlsx"])
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert sep.get(d["xuat"]["csv"]).status_code == 404  # mã tải chỉ dùng được bởi người đã hỏi
    _vai(sep, an.get("/api/toi").json()["id"], "khach")
    assert an.get(d["xuat"]["csv"]).status_code == 403


def test_cong_cu_cua_toi_chi_doc_cua_chinh_minh(env, monkeypatch):
    an, binh = vao(env, "t-an"), vao(env, "t-binh")
    ida, idb = an.get("/api/toi").json()["id"], binh.get("/api/toi").json()["id"]
    with env["db"]() as db:
        for uid, muc in ((ida, 100.0), (idb, 200.0), (idb, 300.0)):
            db.add(wu.WebPriceLevel(user_id=uid, ma="VRE", chieu="duoi", muc=muc, tao_luc=wu.now_utc()))
        db.commit()
    monkeypatch.setattr(web_cw, "compute", lambda path, body: {"luc": "x", "co_phien": False, "muc": [{**m, "gia": None, "cham": None} for m in body["muc"]]})
    with env["db"]() as db:
        user_a = db.get(wu.WebUser, ida)
        out = t.tools_for(db, user_a)["my_levels"][0]()
        assert [m["muc"] for m in out["muc"]] == [100.0]


def test_nhat_ky_moi_cau_va_gop_y(env, hoi_that):
    an = vao(env, "t-an")
    d = an.post("/api/hoi-ai", json={"cau_hoi": "Hôm nay tự doanh làm gì?"}, headers=ORIGIN).json()
    (f,) = hoi_that["dir"].glob("2*.jsonl")
    (row,) = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
    assert row["id"] == d["id"] and row["cau_hoi"] == "Hôm nay tự doanh làm gì?" and row["ket_qua"] == "tra_loi"
    assert row["vai"] == "khach" and row["cong_cu"] == ["cw_now"] and row["tra_loi"] == "Bảng chứng quyền."
    assert "email" not in json.dumps(row) and "an@example.com" not in f.read_text(encoding="utf-8")
    # góp ý: 👎 rồi ghi câu đúng; người khác không góp ý được cho câu của An
    assert an.post("/api/hoi-ai/gop-y", json={"id": d["id"], "danh_gia": "xuong"}, headers=ORIGIN).status_code == 200
    r = an.post("/api/hoi-ai/gop-y", json={"id": d["id"], "danh_gia": "xuong", "gop_y": "Phải là phiên 02/12"}, headers=ORIGIN)
    assert r.json() == {"da_ghi": True, "id_cau": d["id"]}
    assert vao(env, "t-binh").post("/api/hoi-ai/gop-y", json={"id": d["id"], "danh_gia": "len"}, headers=ORIGIN).status_code == 404
    assert an.post("/api/hoi-ai/gop-y", json={"id": d["id"], "gop_y": "x" * 501}, headers=ORIGIN).status_code == 422
    assert an.post("/api/hoi-ai/gop-y", json={"id": d["id"]}, headers=ORIGIN).status_code == 422
    (g,) = hoi_that["dir"].glob("gop-y-*.jsonl")
    gy = [json.loads(x) for x in g.read_text(encoding="utf-8").splitlines()]
    assert [x["danh_gia"] for x in gy] == ["xuong", "xuong"] and gy[1]["gop_y"] == "Phải là phiên 02/12"
    assert gy[1]["cau_hoi"] == "Hôm nay tự doanh làm gì?" and gy[1]["tra_loi"] == "Bảng chứng quyền."
    # bộ nhớ trống (máy chủ chạy lại): vẫn tìm được câu trong nhật ký
    wc._DA_TRA.clear()
    assert an.post("/api/hoi-ai/gop-y", json={"id": d["id"], "danh_gia": "len"}, headers=ORIGIN).status_code == 200
    # script chỉ đọc
    hom_nay = row["luc"][:10]
    assert len(xn.doc(hoi_that["dir"], dt.date.fromisoformat(hom_nay), dt.date.fromisoformat(hom_nay))) == 1
    assert len(xn.doc(hoi_that["dir"], dt.date.fromisoformat(hom_nay), dt.date.fromisoformat(hom_nay), "gop-y-")) == 3
    assert xn.tom_tat([row])["so_cau"] == 1


def test_cau_ngoai_le_gan_nham_khai_niem_van_tu_choi(ds):
    """Lượt chấm 50 câu (03/12): "viết code Python" bị gắn loại khái niệm + unsupported, bản đầu lại tự tra từ điển rồi trả lời."""
    ds["kich_ban"] = [{"loai": "khai_niem", "y": "code", "calls": [], "unsupported": "viết code"}]
    r = wc.answer_question("Viết code Python đọc Excel", "nhan_vien", TOOLS, U, HOM_NAY)
    assert r["kieu"] == "tu_choi" and len(ds["goi"]) == 1


def test_dinh_gia_co_ca_muc_gia_thap_hon_gia_tri_hop_ly(monkeypatch):
    """FPT 45.600 đ, giá trị hợp lý 93.765 đ: upside 105,6%, giá thấp hơn giá trị hợp lý 1 − 45.600 ÷ 93.765 = 51,4%."""
    from valuation.services import web_valuation

    monkeypatch.setattr(web_valuation, "valuation", lambda db, ma: {"gia": 45600.0, "fv": 93765.0, "upside": 105.62, "khuyen_nghi": "BUY", "duoc_cong_bo": True, "co": []})
    monkeypatch.setattr(t, "_db_call", lambda fn, *a: fn(None, *a))
    (r,) = t.tool_valuate_web(["FPT"])
    assert r["nhan_he_thong"] == "MUA" and r["upside_pct"] == 105.6 and r["gia_thap_hon_gia_tri_hop_ly_pct"] == 51.4
