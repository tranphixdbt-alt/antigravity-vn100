"""Web hợp nhất, lát 4 (docs/PLAN_WEB_HOP_NHAT.md mục 12): cầu nối sang dịch vụ chứng quyền.

Cầu nối không tính gì nên test kiểm đúng ba việc: JSON đi qua nguyên vẹn, chỉ đường dẫn trong danh sách
cho phép mới được gọi, lỗi của dịch vụ được báo đúng mã và đúng câu. Dịch vụ là giả (httpx.MockTransport),
không mở kết nối mạng nào.
"""

from __future__ import annotations

import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from valuation.api import web_main
from valuation.config import load_defaults, settings
from valuation.services import web_cw

# từ lát 5a route số liệu đòi tài khoản đã duyệt; các test này kiểm số liệu nên đi qua bằng fixture
pytestmark = pytest.mark.usefixtures("web_approved")

# Số của CVRE2609 ở lần quét 17/11/2026, chép tay từ file quét của cw_scanner
CW_ROW = {"ma": "CVRE2609", "gia_mua": 1140, "hop_ly": 1397, "dat_re": -18.4}


@pytest.fixture
def service(monkeypatch):
    """Dịch vụ chứng quyền giả: ghi lại đường dẫn được gọi, trả theo bảng `replies`."""
    called: list[str] = []
    replies: dict[str, tuple[int, object]] = {
        "/api/chung-quyen": (200, {"co": True, "tong": 1, "cw": [CW_ROW]}),
        "/api/chung-quyen/CVRE2609": (200, {"cw": CW_ROW, "tieu_chi": []}),
        "/api/trang-cu/cw/CVRE2609": (200, {"html": "<p>trang cũ</p>"}),
        "/api/trang-cu/etf/E1VFVN30": (200, {"html": "<p>quỹ</p>"}),
        "/api/trang-cu/phai-sinh/VN30F1M": (200, {"html": "<p>hợp đồng</p>"}),
        "/api/etf": (503, {"loi": "Đang quét dữ liệu, thử lại sau ít phút."}),
        "/api/phai-sinh": (500, {"loi": "Không tải được dữ liệu (ConnectionError)"}),
        "/api/chung-quyen/CXXX9999": (404, {"loi": "Không có mã này."}),
        "/api/chung-quyen/bay-gio": (200, {"co": True, "truc_tiep": True, "luc": "2026-12-03T13:02:34", "cw": [CW_ROW]}),
        "/api/chung-quyen/CVRE2609/bay-gio": (200, {"truc_tiep": True, "cw": CW_ROW}),
        "/api/etf/bay-gio": (200, {"co": True, "truc_tiep": True, "luc_truc_tiep": "2026-12-03T13:15:21"}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request.url.path)
        status, body = replies[request.url.path]
        return httpx.Response(status, json=body)

    def no_socket(*_args, **_kwargs):
        raise AssertionError("test không được mở kết nối mạng")

    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setattr(
        web_cw,
        "_client",
        lambda: httpx.Client(
            base_url="http://cw.test", transport=httpx.MockTransport(handler)
        ),
    )
    return called


@pytest.fixture
def client():
    return TestClient(web_main.app)


def test_json_di_qua_nguyen_ven(service, client):
    r = client.get("/api/chung-quyen")
    assert r.status_code == 200
    # ca kiểm tay: 1140 / 1397 − 1 = −18,4% đúng số file quét; cầu nối không được làm tròn hay đổi số
    body = r.json()
    trang_chu = body.pop(
        "trang_chu"
    )  # phần thêm cho ô trang Hôm nay (D151), xem test riêng bên dưới
    assert body == {"co": True, "tong": 1, "cw": [CW_ROW]}
    assert trang_chu["ma"] == []  # CW_ROW không có nhóm nên không lên ô trang chủ
    assert round((1140 / 1397 - 1) * 100, 1) == r.json()["cw"][0]["dat_re"]
    assert client.get("/api/chung-quyen/CVRE2609").json()["cw"] == CW_ROW
    assert service == ["/api/chung-quyen", "/api/chung-quyen/CVRE2609"]


# D151: năm dòng đầu chép từ lần quét 14:02 03/12/2026 (btinvest.vn/api/chung-quyen); ba dòng CTEST là dòng giả
# để kiểm nhóm khác, thiếu hòa vốn và hòa vốn âm
QUET_0312 = [
    {"ma": "CVRE2610", "nhom": "NÊN XEM XÉT", "hoa_von": 12.5},
    {"ma": "CVRE2609", "nhom": "NÊN XEM XÉT", "hoa_von": 5.2},
    {"ma": "CTCB2624", "nhom": "NÊN XEM XÉT", "hoa_von": 9.0},
    {"ma": "CMWG2627", "nhom": "NÊN XEM XÉT", "hoa_von": 8.7},
    {"ma": "CHDB2615", "nhom": "NÊN XEM XÉT", "hoa_von": 4.2},
    {"ma": "CTEST001", "nhom": "THEO DÕI", "hoa_von": 3.0},
    {"ma": "CTEST002", "nhom": "NÊN XEM XÉT", "hoa_von": None},
    {"ma": "CTEST003", "nhom": "NÊN XEM XÉT", "hoa_von": -1.5},
]
# tính tay với ngưỡng 9: 12,5 loại; 5,2 lấy; 9,0 bằng ngưỡng nên loại ("dưới 9%"); 8,7 lấy; 4,2 lấy;
# Theo dõi loại dù hòa vốn 3,0; thiếu hòa vốn loại; −1,5 (cổ phiếu đã cao hơn điểm hòa vốn) lấy; giữ thứ tự quét
CHON_0312 = ["CVRE2609", "CMWG2627", "CHDB2615", "CTEST003"]


def test_o_trang_chu_chi_lay_nen_xem_xet_hoa_von_duoi_nguong():
    assert web_cw.home_picks({"cw": QUET_0312}, 9) == CHON_0312
    assert web_cw.home_picks({"co": False}, 9) == []
    assert web_cw.home_picks(None, 9) == []
    assert load_defaults()["web"]["home_cw_max_break_even_pct"] == 9


def test_api_chung_quyen_kem_o_trang_chu_va_giu_nguyen_so(monkeypatch, client):
    monkeypatch.setattr(
        web_cw,
        "fetch",
        lambda path: {"co": True, "tong": 8, "cw": [dict(r) for r in QUET_0312]},
    )
    body = client.get("/api/chung-quyen").json()
    assert body["trang_chu"] == {"hoa_von_duoi": 9, "ma": CHON_0312}
    assert (
        body["cw"] == QUET_0312 and body["tong"] == 8
    )  # tab Chứng quyền vẫn nhận đủ danh sách
    # đường số trực tiếp (D144) mà trang Hôm nay dùng trong phiên: lọc đúng như vậy trên chính số trực tiếp
    goi: list[str] = []

    def truc_tiep(path: str) -> dict:
        goi.append(path)
        return {"co": True, "truc_tiep": True, "cw": [dict(r) for r in QUET_0312]}

    monkeypatch.setattr(web_cw, "fetch", truc_tiep)
    song = client.get("/api/chung-quyen/bay-gio").json()
    assert song["trang_chu"]["ma"] == CHON_0312 and song["truc_tiep"] is True
    assert goi == ["/api/chung-quyen/bay-gio"]
    # chưa có lần quét nào: không có gì để lọc
    monkeypatch.setattr(web_cw, "fetch", lambda path: {"co": False})
    assert "trang_chu" not in client.get("/api/chung-quyen").json()
    assert "trang_chu" not in client.get("/api/chung-quyen/bay-gio").json()


def test_trang_cu_theo_tung_loai(service, client):
    assert client.get("/api/chung-quyen/CVRE2609/trang-cu").json() == {
        "html": "<p>trang cũ</p>"
    }
    assert client.get("/api/etf/E1VFVN30/trang-cu").json() == {"html": "<p>quỹ</p>"}
    assert client.get("/api/phai-sinh/VN30F1M/trang-cu").json() == {
        "html": "<p>hợp đồng</p>"
    }
    assert service == [
        "/api/trang-cu/cw/CVRE2609",
        "/api/trang-cu/etf/E1VFVN30",
        "/api/trang-cu/phai-sinh/VN30F1M",
    ]


def test_loi_cua_dich_vu_bao_dung_ma_va_cau(service, client):
    dang_quet = client.get("/api/etf")
    assert dang_quet.status_code == 503
    assert dang_quet.json()["detail"] == "Đang quét dữ liệu, thử lại sau ít phút."
    ma_la = client.get("/api/chung-quyen/CXXX9999")
    assert ma_la.status_code == 404 and ma_la.json()["detail"] == "Không có mã này."
    # lỗi lúc tính ở dịch vụ (500) thành 502 ở đây, giữ nguyên câu báo để biết lỗi gì
    loi = client.get("/api/phai-sinh")
    assert loi.status_code == 502 and "ConnectionError" in loi.json()["detail"]


def test_ma_sai_mau_khong_goi_dich_vu(service, client):
    assert client.get("/api/chung-quyen/cvre2609").status_code == 422
    assert client.get("/api/chung-quyen/CV").status_code == 422
    assert client.get("/api/phai-sinh/VN30F9Z/trang-cu").status_code == 422
    assert client.get("/api/etf/..%2F..%2Fquet/trang-cu").status_code in (404, 422)
    assert service == []


def test_chi_duong_dan_trong_danh_sach(service):
    for path in (
        "/quet",
        "/api/chung-quyen/../quet",
        "/api/trang-cu/cw/cvre2609",
        "/api/trang-cu/phai-sinh/VN30F9Z",
        "/api/chung-quyen?von=1",
        "/danh-muc/them",
        "/canh-bao/tin",  # tin của web cũ có mức giá và danh mục dùng chung: web mới không đọc
        "/api/canh-bao/tin/x",
        "/canh-bao/them",
    ):
        with pytest.raises(web_cw.CwServiceError) as exc:
            web_cw.fetch(path)
        assert exc.value.status == 404
    for path in ("/api/tinh/khac", "/canh-bao/them", "/canh-bao/xoa", "/quet"):
        with pytest.raises(web_cw.CwServiceError) as exc:
            web_cw.compute(path, {})
        assert exc.value.status == 404
    assert service == []


def test_duong_canh_bao_va_muc_gia_di_qua(monkeypatch):
    """Lát 5c: hai đường GET cảnh báo chung và đường POST chỉ tính mức giá; lỗi 422 của dịch vụ giữ nguyên."""
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(422, json={"loi": "VPB không có trên bảng giá"})
        return httpx.Response(200, json={"ngoai_gio": True, "tin": []})

    monkeypatch.setattr(
        web_cw,
        "_client",
        lambda: httpx.Client(
            base_url="http://cw.test", transport=httpx.MockTransport(handler)
        ),
    )
    assert web_cw.fetch("/api/canh-bao")["ngoai_gio"] is True
    assert web_cw.fetch("/api/canh-bao/tin")["tin"] == []
    with pytest.raises(web_cw.CwServiceError) as exc:
        web_cw.compute("/api/tinh/muc-gia", {"muc": []})
    assert exc.value.status == 422 and exc.value.detail == "VPB không có trên bảng giá"
    assert seen == [
        ("GET", "/api/canh-bao"),
        ("GET", "/api/canh-bao/tin"),
        ("POST", "/api/tinh/muc-gia"),
    ]


def test_mat_ket_noi_bao_503(monkeypatch, client):
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("từ chối kết nối", request=request)

    monkeypatch.setattr(
        web_cw,
        "_client",
        lambda: httpx.Client(
            base_url="http://cw.test", transport=httpx.MockTransport(down)
        ),
    )
    r = client.get("/api/chung-quyen")
    assert r.status_code == 503
    assert "Chưa kết nối được dịch vụ chứng quyền" in r.json()["detail"]
    assert "ConnectError" in r.json()["detail"]


def test_noi_dung_khong_phai_json_bao_502(monkeypatch):
    monkeypatch.setattr(
        web_cw,
        "_client",
        lambda: httpx.Client(
            base_url="http://cw.test",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, text="<html>trang chờ</html>")
            ),
        ),
    )
    with pytest.raises(web_cw.CwServiceError) as exc:
        web_cw.fetch("/api/etf")
    assert exc.value.status == 502


def test_cau_hinh_tro_ve_may_nay():
    """Địa chỉ dịch vụ nằm trong config, mặc định là chính máy này (không gọi ra ngoài)."""
    cfg = load_defaults()["web"]
    assert cfg["cw_base_url"].startswith(("http://127.0.0.1:", "http://localhost:"))
    assert cfg["cw_timeout_seconds"] > 0


def test_dia_chi_dich_vu_doi_duoc_bang_bien_moi_truong(monkeypatch):
    """Lát 6: trên VPS dịch vụ chứng quyền là container khác, địa chỉ lấy từ WEB_CW_BASE_URL."""
    monkeypatch.setattr(settings, "web_cw_base_url", "")
    assert web_cw.base_url() == load_defaults()["web"]["cw_base_url"]
    monkeypatch.setattr(settings, "web_cw_base_url", "  http://chungquyen:8000 ")
    assert web_cw.base_url() == "http://chungquyen:8000"
    with web_cw._client() as c:
        assert str(c.base_url) == "http://chungquyen:8000"
    # địa chỉ lạ: báo lỗi cấu hình, không gọi đi đâu
    monkeypatch.setattr(settings, "web_cw_base_url", "chungquyen:8000")
    with pytest.raises(web_cw.CwServiceError) as exc:
        web_cw.fetch("/api/etf")
    assert exc.value.status == 503
    assert "WEB_CW_BASE_URL" in exc.value.detail


def test_d144_bang_truc_tiep_va_to_truc_tiep_di_qua(service, client):
    """D143/D144: bảng và tờ chứng quyền số trực tiếp; "bay-gio" không bị route theo mã nuốt (422)."""
    r = client.get("/api/chung-quyen/bay-gio")
    assert r.status_code == 200 and r.json()["truc_tiep"] and r.json()["cw"] == [CW_ROW]
    assert client.get("/api/chung-quyen/CVRE2609/bay-gio").json()["cw"] == CW_ROW
    assert service == ["/api/chung-quyen/bay-gio", "/api/chung-quyen/CVRE2609/bay-gio"]
    for path in ("/api/chung-quyen/bay-gio/x", "/api/chung-quyen/bay-gio/bay-gio", "/api/chung-quyen/BAY-GIO"):
        with pytest.raises(web_cw.CwServiceError):
            web_cw.fetch(path)


def test_d145_etf_truc_tiep_di_qua(service, client):
    r = client.get("/api/etf/bay-gio")
    assert r.status_code == 200 and r.json()["truc_tiep"] and service == ["/api/etf/bay-gio"]
    for path in ("/api/etf/bay-gio/x", "/api/etf/BAY-GIO"):
        with pytest.raises(web_cw.CwServiceError):
            web_cw.fetch(path)
