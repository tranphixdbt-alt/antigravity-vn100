"""D156 (Chủ 04/12/2026): Hỏi Ếch đọc dự đoán đảo chiều của Agent Đảo chiều và đặt mức giá cảnh báo ngay trong chat.

Kiểm: công cụ `reversal` (quyền theo vai: khách chưa xem; câu trả lời luôn kèm tỷ lệ đúng lịch sử + giờ chốt số),
hiểu lệnh đặt/xóa bằng Python, luồng đề xuất → xác nhận qua API thật (chỉ ghi khi bấm, chỉ của chính mình, dùng một lần,
không tính lượt khi bấm, chặn mã sai / mức xa / đủ 50 mức / đặt cho người khác), nhật ký không email. Không mở mạng.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from tests.test_web_auth import ORIGIN, coin_env
from tests.test_web_portfolio import vao
from valuation.db import web_user as wu
from valuation.services import web_chat as wc
from valuation.services import web_chat_alert as wca
from valuation.services import web_chat_tools as t
from valuation.services import web_cw

U = frozenset({"FPT", "VIC", "HPG", "VRE"})
HOM_NAY = dt.date(2026, 12, 4)

DAO = {
    "phien_ban": 1,
    "luc_chot": "2026-12-04T18:26",
    "che_do": "bong",
    "ghi_chu": "Agent Đảo chiều đang CHẠY BÓNG, chưa kiểm chứng đủ.",
    "lich_su": {"ky": "2025-12-04 đến 2026-12-04"},
    "thi_truong": {
        "crypto": {
            "ten": "Crypto",
            "luc_cham": "2026-12-04T18:23",
            "chieu": {
                "TANG": {"trang_thai": "Cảnh giác", "so_nhom_dat": 5, "tong_nhom": 7, "moc_xac_nhan": 54574.0, "moc_sai": 49690.0,
                         "ty_le_dung_lich_su": {"dung_chieu_7_ngay": 2, "so_tin_cham_7_ngay": 8}},
                "GIAM": {"trang_thai": "Bình thường", "so_nhom_dat": 3, "tong_nhom": 7,
                         "ty_le_dung_lich_su": {"dung_chieu_7_ngay": 2, "so_tin_cham_7_ngay": 2}},
            },
            "tin_gan_nhat": [{"loai": "Hủy", "luc": "2026-12-04T15:08+07:00", "ly_do": "thủng mốc sai 50.346"}],
        },
        "ck": {
            "ten": "Chứng khoán",
            "luc_cham": "2026-12-04T15:10",
            "chieu": {
                "TANG": {"trang_thai": "Bình thường", "so_nhom_dat": 1, "tong_nhom": 6,
                         "ty_le_dung_lich_su": {"dung_chieu_7_ngay": 1, "so_tin_cham_7_ngay": 3}},
                "GIAM": {"trang_thai": "Bình thường", "so_nhom_dat": 0, "tong_nhom": 6,
                         "ty_le_dung_lich_su": {"dung_chieu_7_ngay": 2, "so_tin_cham_7_ngay": 3}},
            },
            "tin_gan_nhat": [],
        },
    },
}


class NV:
    vai = "nhan_vien"


class KH:
    vai = "khach"


@pytest.fixture
def tep_dao(tmp_path, monkeypatch):
    f = tmp_path / "dao_chieu.json"
    f.write_text(json.dumps(DAO, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(t, "_reversal_file", lambda: f)
    return f


# ---------- công cụ reversal ----------


def test_reversal_nhan_vien_doc_du_khach_chua_xem(tep_dao):
    d = t.tool_reversal(None, NV())
    assert set(d["thi_truong"]) == {"crypto", "ck"} and d["luc_chot"] == "2026-12-04T18:26"
    assert d["ty_le_dung_chu"] == "Crypto TĂNG 2/8, GIẢM 2/2; Chứng khoán TĂNG 1/3, GIẢM 2/3"
    assert set(t.tool_reversal(None, NV(), "ck")["thi_truong"]) == {"ck"}
    assert t.tool_reversal(None, KH()) == {"error": t.DAO_CHIEU_KHACH}
    # tệp cũ → ghi rõ số có thể đã cũ; tệp thiếu → lỗi rõ, không bịa
    v = t.reversal_view(DAO, None, dt.datetime(2026, 12, 5, 9, 0, tzinfo=dt.timezone(dt.timedelta(hours=7))))
    assert v["tuoi_phut"] == 874 and "đã cũ" in v["so_cu"]
    tep_dao.unlink()
    assert "chưa có tệp" in t.tool_reversal(None, NV())["error"]


def test_reversal_tham_so_va_buoc_nguoi_hoi(tep_dao):
    calls, _ = t.validate_web({"calls": [{"tool": "reversal", "args": {"thi_truong": "ck"}}, {"tool": "reversal", "args": {"thi_truong": "x"}}]},
                              U, {"max_calls": 4}, t.tools_for(None, NV()))
    assert calls == [("reversal", {"thi_truong": "ck"}), ("reversal", {"thi_truong": None})]
    # công cụ đã buộc sẵn người hỏi: khách gọi thẳng vẫn bị chặn
    assert t.tools_for(None, KH())["reversal"][0]() == {"error": t.DAO_CHIEU_KHACH}


@pytest.fixture
def ds(monkeypatch):
    st: dict = {"kich_ban": [], "goi": []}

    def fake(prompt, system, max_tokens, temperature, json_mode):
        st["goi"].append({"prompt": prompt, "system": system})
        return json.dumps(st["kich_ban"].pop(0), ensure_ascii=False), {"prompt_tokens": 100, "completion_tokens": 10}

    monkeypatch.setattr(wc, "_deepseek", fake)
    monkeypatch.setattr(wc.assistant, "sectors", lambda: ["Ngân hàng"])
    monkeypatch.setattr(wc.assistant, "_today", lambda: HOM_NAY)
    return st


PLAN_DAO = {"loai": "phan_tich", "y": "Thị trường có đảo chiều không", "calls": [{"tool": "reversal", "args": {}}]}


def test_tra_loi_dao_chieu_luon_kem_ty_le_dung_va_gio_chot(ds, tep_dao):
    ds["kich_ban"] = [
        PLAN_DAO,
        {"ket_luan": "Chưa có tin đảo chiều mới; crypto chiều TĂNG ở mức Cảnh giác, 5/7 nhóm.",
         "so_lieu": ["Mốc xác nhận 54.574, mốc sai 49.690"], "giai_thich": "", "dieu_lam_sai": "Thủng 49.690 thì sai.",
         "goi_y": ["a?", "b?"]},
    ]
    r = wc.answer_question("Thị trường có dấu hiệu đảo chiều không?", "nhan_vien", t.tools_for(None, NV()), U, HOM_NAY)
    assert r["kiem_so"]["lech_cuoi"] == 0
    assert "**Tỷ lệ đúng lịch sử** (2025-12-04 đến 2026-12-04, đúng chiều sau 7 ngày): Crypto TĂNG 2/8, GIẢM 2/2; Chứng khoán TĂNG 1/3, GIẢM 2/3." in r["tra_loi"]
    assert "đang chạy bóng, chưa kiểm chứng đủ. Số chốt lúc 18:26 04/12/2026." in r["tra_loi"]
    assert "Nguồn: Agent Đảo chiều của đội (chạy bóng), 18:26 04/12/2026." in r["tra_loi"]
    assert "THỬ NGHIỆM" in ds["goi"][1]["system"]


def test_khach_hoi_dao_chieu_thi_bao_dang_thu_nghiem(ds, tep_dao):
    ds["kich_ban"] = [PLAN_DAO]
    r = wc.answer_question("Thị trường có dấu hiệu đảo chiều không?", "khach", t.tools_for(None, KH()), U, HOM_NAY)
    assert r["kieu"] == "tu_choi" and "đang thử nghiệm" in r["ly_do"] and len(ds["goi"]) == 1  # không đọc tệp, không gọi lượt 2


# ---------- hiểu lệnh đặt / xóa ----------


@pytest.mark.parametrize(
    "cau,ky_vong",
    [
        ("báo tôi khi FPT xuống 45.000", {"hanh_dong": "dat", "ma": "FPT", "chieu": "duoi", "muc": 45000.0}),
        ("đặt cảnh báo CVRE2610 lên 600", {"hanh_dong": "dat", "ma": "CVRE2610", "chieu": "tren", "muc": 600.0}),
        ("báo khi VN30F1M dưới 1.700", {"hanh_dong": "dat", "ma": "VN30F1M", "chieu": "duoi", "muc": 1700.0}),
        ("bao toi khi fpt len 120k ghi chú: chốt lời", {"hanh_dong": "dat", "ma": "FPT", "chieu": "tren", "muc": 120000.0, "ghi_chu": "chốt lời"}),
        ("báo tôi khi CVRE2610 xuống 0,6", {"hanh_dong": "dat", "ma": "CVRE2610", "chieu": "duoi", "muc": 600.0}),
        ("báo khi HPG chạm 30", {"hanh_dong": "dat", "ma": "HPG", "chieu": None, "muc": 30000.0}),
        ("xóa cảnh báo FPT", {"hanh_dong": "xoa", "ma": "FPT", "muc": None}),
        ("đặt cảnh báo cho tài khoản khác FPT 45000", {"hanh_dong": "nguoi_khac"}),
        ("Báo cáo AI của FPT năm 2025", None),
        ("chứng quyền nào có cảnh báo hôm nay?", None),
        ("FPT giảm xuống 45.000 thì sao", None),
        ("Cảnh báo CVRE2609 giảm 15% hôm nay là sao?", None),
        ("Chuông cảnh báo FPT lên 50.000 có không?", None),
        ("cảnh báo tôi khi VIC lên 200.000", {"hanh_dong": "dat", "ma": "VIC", "chieu": "tren", "muc": 200000.0}),
        ("báo tôi khi FPT xuống 45.000, ghi chú: mua", {"hanh_dong": "dat", "ma": "FPT", "chieu": "duoi", "muc": 45000.0, "ghi_chu": "mua"}),
        ("tạo cảnh báo FPT dưới 45.000", {"hanh_dong": "dat", "ma": "FPT", "chieu": "duoi", "muc": 45000.0}),
        ("Thị trường có dấu hiệu đảo chiều không?", None),
    ],
)
def test_hieu_lenh_dat_xoa(cau, ky_vong):
    r = wca.hieu(cau, U)
    if ky_vong is None:
        assert r is None
    else:
        assert {k: r.get(k) for k in ky_vong} == ky_vong


def test_y_cua_ai_chuan_hoa_don_vi():
    assert wca.tu_ai({"hanh_dong": "dat", "ma": "fpt", "chieu": "lên", "muc": "45,5"}) == {
        "hanh_dong": "dat", "ma": "FPT", "chieu": None, "muc": None, "ghi_chu": ""}
    assert wca.tu_ai({"hanh_dong": "dat", "ma": "FPT", "chieu": "tren", "muc": 45.5})["muc"] == 45500.0


def test_cau_kho_qua_ai_tra_canh_bao(ds):
    ds["kich_ban"] = [{"loai": "tra_so", "y": "đặt", "calls": [], "canh_bao": {"hanh_dong": "dat", "ma": "FPT", "chieu": None, "muc": 45500}}]
    r = wc.answer_question("đặt cảnh báo FPT 45,5", "khach", t.tools_for(None, KH()), U, HOM_NAY)
    assert r["kieu"] == "canh_bao" and r["canh_bao"]["muc"] == 45500 and len(ds["goi"]) == 1


# ---------- luồng đề xuất → xác nhận qua API thật ----------


@pytest.fixture
def env(tmp_path, monkeypatch):
    yield from coin_env(tmp_path, monkeypatch)


@pytest.fixture
def gia(monkeypatch, tmp_path):
    st = {"gia": 46100.0, "kiem": []}

    def compute(path, body):
        assert path == "/api/tinh/muc-gia"
        if body.get("chi_kiem"):
            m = body["muc"][0]
            st["kiem"].append(m["ma"])
            if m["ma"] == "ZZZ":
                raise web_cw.CwServiceError(422, "mức thứ 1: ZZZ không có trên bảng giá (mã sai hoặc đã hủy niêm yết)")
            return {"hop_le": True}
        return {"luc": "2026-12-04T10:00:00", "co_phien": True, "muc": [{**m, "gia": st["gia"], "cham": False} for m in body["muc"]]}

    def khong_ai(*a, **k):
        raise AssertionError("lệnh rõ ràng không được gọi AI")

    monkeypatch.setattr(web_cw, "compute", compute)
    monkeypatch.setattr(wc, "answer_question", khong_ai)
    monkeypatch.setattr(wc.assistant, "vn100", lambda: U)
    monkeypatch.setattr(wc, "log_dir", lambda: tmp_path / "hoi_ech")
    return st


def _muc(env, uid):
    with env["db"]() as db:
        return [(m.ma, m.chieu, m.muc, m.xoa_luc is None) for m in db.query(wu.WebPriceLevel).filter_by(user_id=uid).order_by(wu.WebPriceLevel.id)]


def _hoi(c, cau):
    return c.post("/api/hoi-ai", json={"cau_hoi": cau}, headers=ORIGIN).json()


def _xn(c, ma, chon=0, dong_y=True):
    return c.post("/api/hoi-ai/xac-nhan", json={"ma": ma, "chon": chon, "dong_y": dong_y}, headers=ORIGIN)


def test_dat_chi_ghi_khi_xac_nhan_cua_chinh_minh_mot_lan(env, gia, tmp_path):
    an, binh = vao(env, "t-an"), vao(env, "t-binh")
    ida = an.get("/api/toi").json()["id"]
    truoc = an.get("/api/hoi-ai").json()["con_lai"]
    d = _hoi(an, "báo tôi khi FPT xuống 45.000 ghi chú: mua thêm")
    assert d["xac_nhan"]["lua_chon"] == [{"chon": 0, "nhan": "Xác nhận đặt"}] and d["goi_y"] == []
    assert "Ếch hiểu là: **báo khi FPT xuống tới 45.000 đ** (ghi chú: mua thêm)." in d["tra_loi"]
    assert "Giá bây giờ: 46.100 đ; mức cách giá −2,4% (số lúc 10:00 04/12)." in d["tra_loi"]
    assert "Web chỉ báo khi đang mở" in d["tra_loi"] and "Bạn đang có 0/50 mức." in d["tra_loi"]
    assert d["con_lai"] == truoc - 1 and _muc(env, ida) == []  # đề xuất tính 1 lượt, CHƯA ghi gì
    tok = d["xac_nhan"]["ma"]
    assert _xn(binh, tok).status_code == 404 and _muc(env, ida) == []  # người khác không bấm được
    r = _xn(an, tok)
    assert r.status_code == 200 and r.json()["ket_qua"] == "da_dat" and r.json()["tra_loi"].startswith("Đã đặt: báo khi FPT xuống tới 45.000 đ.")
    assert _muc(env, ida) == [("FPT", "duoi", 45000.0, True)]
    assert _xn(an, tok).status_code == 404  # dùng một lần
    assert an.get("/api/hoi-ai").json()["con_lai"] == truoc - 1  # bấm xác nhận không tính lượt
    with env["db"]() as db:
        assert db.query(wu.WebAudit).filter_by(viec="them_muc_gia", user_id=ida).count() == 1
    # đặt lại đúng mức đang có: báo trùng, không tính lượt
    d2 = _hoi(an, "báo tôi khi FPT xuống 45.000")
    assert d2["xac_nhan"] is None and "đã có mức này" in d2["tra_loi"] and d2["con_lai"] == truoc - 1
    # nhật ký: đề xuất + xác nhận, không email
    rows = [json.loads(x) for x in next((tmp_path / "hoi_ech").glob("2*.jsonl")).read_text(encoding="utf-8").splitlines()]
    assert [r.get("ket_qua") for r in rows] == ["de_xuat_canh_bao", "loi", "da_dat", "loi", "tu_choi_canh_bao"]
    assert rows[2]["loai"] == "xac_nhan_canh_bao" and rows[2]["ma"] == "FPT" and rows[2]["muc"] == 45000.0
    assert "an@example.com" not in json.dumps(rows) and all("email" not in r for r in rows)


def test_huy_va_xoa_can_xac_nhan(env, gia):
    an = vao(env, "t-an")
    ida = an.get("/api/toi").json()["id"]
    d = _hoi(an, "đặt cảnh báo CVRE2610 lên 600")
    r = _xn(an, d["xac_nhan"]["ma"], None, False)
    assert r.json() == {"ket_qua": "huy", "tra_loi": "Đã hủy, Ếch không đặt gì."} and _muc(env, ida) == []
    gia["gia"] = 1650.0
    d = _hoi(an, "báo khi VN30F1M dưới 1.600")
    assert "báo khi VN30F1M xuống tới 1.600 điểm" in d["tra_loi"]
    _xn(an, d["xac_nhan"]["ma"])
    gia["gia"] = 46100.0
    d = _hoi(an, "báo khi HPG chạm 30.000")  # không nói chiều: so với giá bây giờ 46.100 → xuống tới
    assert "báo khi HPG xuống tới 30.000 đ" in d["tra_loi"]
    _xn(an, d["xac_nhan"]["ma"])
    assert [x[:3] for x in _muc(env, ida)] == [("VN30F1M", "duoi", 1600.0), ("HPG", "duoi", 30000.0)]
    d = _hoi(an, "xóa cảnh báo HPG")
    assert d["xac_nhan"]["hanh_dong"] == "xoa" and len(d["xac_nhan"]["lua_chon"]) == 1 and _muc(env, ida)[1][3] is True
    r = _xn(an, d["xac_nhan"]["ma"], 0)
    assert r.json()["ket_qua"] == "da_xoa" and _muc(env, ida)[1][3] is False and _muc(env, ida)[0][3] is True
    assert "không có mức giá cảnh báo nào của FPT" in _hoi(an, "xóa cảnh báo FPT")["tra_loi"]


def test_chan_ma_sai_muc_xa_du_50_va_nguoi_khac(env, gia):
    an = vao(env, "t-an")
    ida = an.get("/api/toi").json()["id"]
    truoc = an.get("/api/hoi-ai").json()["con_lai"]
    d = _hoi(an, "báo tôi khi ZZZ xuống 45.000")
    assert d["xac_nhan"] is None and "ZZZ không có trên bảng giá" in d["tra_loi"]
    d = _hoi(an, "báo tôi khi FPT xuống 4.500")  # cách giá 90%: nghi sai mức
    assert d["xac_nhan"] is None and "quá 50%" in d["tra_loi"]
    d = _hoi(an, "đặt cảnh báo cho tài khoản khác FPT xuống 45000")
    assert d["xac_nhan"] is None and "chính tài khoản của bạn" in d["tra_loi"]
    assert an.get("/api/hoi-ai").json()["con_lai"] == truoc  # từ chối không tính lượt
    with env["db"]() as db:
        for i in range(50):
            db.add(wu.WebPriceLevel(user_id=ida, ma="VRE", chieu="duoi", muc=20000.0 + i, tao_luc=wu.now_utc()))
        db.commit()
    d = _hoi(an, "báo tôi khi FPT xuống 45.000")
    assert d["xac_nhan"] is None and "đủ 50 mức" in d["tra_loi"] and len(_muc(env, ida)) == 50


def test_xac_nhan_lai_kiem_gioi_han_50(env, gia):
    """Đề xuất lúc còn chỗ, tới lúc bấm đã đủ 50 (đặt ở thẻ khác): web_alerts.add_level vẫn chặn."""
    an = vao(env, "t-an")
    ida = an.get("/api/toi").json()["id"]
    d = _hoi(an, "báo tôi khi FPT xuống 45.000")
    with env["db"]() as db:
        for i in range(50):
            db.add(wu.WebPriceLevel(user_id=ida, ma="VRE", chieu="duoi", muc=20000.0 + i, tao_luc=wu.now_utc()))
        db.commit()
    r = _xn(an, d["xac_nhan"]["ma"])
    assert r.status_code == 422 and "Tối đa 50 mức" in r.json()["detail"] and len(_muc(env, ida)) == 50
