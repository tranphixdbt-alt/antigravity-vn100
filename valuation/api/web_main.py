"""API và giao diện tĩnh của web hợp nhất btinvest.vn (docs/PLAN_WEB_HOP_NHAT.md mục 12, 13).

Tách khỏi `valuation.api.main` vì app đó có route ghi DB định giá và khởi động job. Ở đây mọi route số
liệu chỉ GET, chỉ đọc, và chỉ tài khoản đã được duyệt mới gọi được (lát 5a). Route ghi duy nhất là phần
tài khoản ở `web_user_routes.py`, chỉ ghi vào tệp dữ liệu người dùng, không đụng DB định giá.
Chạy tại máy: `uvicorn valuation.api.web_main:app --host 127.0.0.1 --port 8600` (thư mục gốc repo).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path as FsPath
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from starlette.responses import Response

from valuation.api import web_user_routes
from valuation.api.web_deps import SsiViewer, require_approved
from valuation.config import load_defaults
from valuation.db.session import get_read_db
from valuation.services import web_cw, web_flow, web_live, web_market, web_valuation

WEB_DIR = FsPath(__file__).resolve().parents[2] / "web"

app = FastAPI(title="BT Invest web", docs_url=None, redoc_url=None, openapi_url=None)
# mọi route số liệu: phải đăng nhập và đã được Quản trị duyệt
data = APIRouter(dependencies=[Depends(require_approved)])

Db = Annotated[Session, Depends(get_read_db)]
Mode = Annotated[str, Query(pattern="^(loai|gom)$")]
TickerPath = Annotated[str, Path(pattern="^[A-Za-z0-9]{3,4}$")]


def _known(ma: str) -> str:
    ticker = web_flow.normalize_ticker(ma)
    if ticker is None:
        raise HTTPException(status_code=422, detail="Mã không hợp lệ.")
    return ticker


@app.get("/api/suc-khoe")
def suc_khoe() -> dict:
    return {"ok": True}


@data.get("/api/ma")
def danh_sach_ma(db: Db) -> list[dict]:
    """Danh sách mã cho ô tìm kiếm."""
    return web_flow.ticker_list(db)


@data.get("/api/dong-tien")
def dong_tien(db: Db, che_do: Mode = "loai") -> dict:
    """Tóm tắt, bảng ngành và danh sách mã của tab Dòng tiền ngành."""
    return web_flow.overview(db, che_do)


@data.get("/api/co-phieu/{ma}/dong-tien")
def dong_tien_ma(ma: TickerPath, db: Db, che_do: Mode = "loai") -> dict:
    """Thẻ dòng tiền và các bảng chi tiết của một mã."""
    data = web_flow.ticker(db, _known(ma), che_do)
    if data is None:
        raise HTTPException(
            status_code=404, detail="Mã không có trong bảng dòng tiền VN100."
        )
    return data


@data.get("/api/co-phieu/{ma}/bieu-do")
def bieu_do(
    ma: TickerPath,
    db: Db,
    che_do: Mode = "loai",
    khung: str | None = None,
    tang: str | None = None,
    ho_so: bool = False,
    toi: bool = False,
    chi_du_lieu: bool = False,
) -> dict:
    """Biểu đồ giá và dòng tiền nhiều tầng của tab cũ, trả về HTML để nhúng.

    `chi_du_lieu=true` (D128): chỉ dữ liệu các tầng, để trình duyệt thay vào biểu đồ đang mở trong phiên.
    """
    ccfg = load_defaults()["money_flow_chart"]
    rng = khung or ccfg["default_range"]
    if rng not in ccfg["ranges"]:
        raise HTTPException(status_code=422, detail="Khung thời gian không hợp lệ.")
    try:
        layers = web_flow.parse_layers(tang)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    data = web_flow.chart(db, _known(ma), che_do, rng, layers, ho_so, toi, chi_du_lieu)
    if data is None:
        raise HTTPException(
            status_code=404, detail="Mã không có trong bảng dòng tiền VN100."
        )
    return data


@data.get("/api/thi-truong")
def thi_truong(db: Db) -> dict:
    """Tổng quan thị trường: đèn tổng, bốn trụ cột, VN-Index, ngành và mã nổi bật."""
    return web_market.market(db)


@data.get("/api/truc-tiep")
def truc_tiep(db: Db, ssi: SsiViewer, dong_tien: bool = False) -> dict:
    """Giá trong phiên: VN-Index, VN30, mã VN100 tăng giảm mạnh nhất, khối ngoại (Vietcap, nhớ chung cho mọi người).

    D128: kèm `phien_db` (dấu phiên bản số trong DB) để trình duyệt nạp lại các tab khi job vừa ghi; `dong_tien=true`
    (tab Dòng tiền, trang một mã đang mở) kèm khối ngoại ròng của phiên đang chạy theo từng mã và ngành.

    D133: tài khoản của Chủ + đội (`ssi_viewer`) nhận giá khớp + chỉ số từ trạm SSI (market-hub) và `luong`: True
    để mở luồng đẩy `/api/truc-tiep/luong`; người khác giữ Vietcap như cũ.
    """
    snap = web_live.snapshot_ssi() if ssi else web_live.snapshot()
    out = snap | {"phien_db": web_flow.data_version(db), "gia_ssi": ssi}
    if dong_tien:
        out["dong_tien"] = web_flow.session_flows(db)
    return web_flow.clean(out)


_LUONG_KHOA = ("chi_so", "noi_bat", "nguon_trang_thai", "loi")


@data.get("/api/truc-tiep/luong")
async def truc_tiep_luong(request: Request, ssi: SsiViewer) -> StreamingResponse:
    """D133: luồng sự kiện từ máy chủ (SSE) cho trang Hôm nay, chỉ người được xem giá SSI. Mỗi giây dựng lại bản SSI
    dùng chung (`web_live.snapshot_ssi`), chỉ gửi khi chỉ số/mã nổi bật/trạng thái nguồn đổi, hoặc mỗi `sse_beat_seconds`
    giây gửi lại để trình duyệt biết nguồn còn sống. Hết giờ giao dịch hoặc sống quá `sse_max_seconds` thì đóng;
    trình duyệt tự quay về hỏi định kỳ. Không ghi gì.
    """
    if not ssi:
        raise HTTPException(status_code=403, detail="Luồng giá trực tiếp chỉ mở cho tài khoản được phép.")
    cfg = load_defaults()["web"]["live"]
    tick, beat, max_s = (float(cfg[k]) for k in ("sse_tick_seconds", "sse_beat_seconds", "sse_max_seconds"))

    async def gen():
        yield "retry: 3000\n\n"
        het = time.monotonic() + max_s
        cu, gui_luc = None, 0.0
        while time.monotonic() < het:
            if await request.is_disconnected():
                return
            snap = web_flow.clean(await asyncio.to_thread(web_live.snapshot_ssi))
            if not snap.get("luong"):
                yield "event: het\ndata: {}\n\n"
                return
            khoa = json.dumps([snap.get(k) for k in _LUONG_KHOA], sort_keys=True, ensure_ascii=False)
            if khoa != cu or time.monotonic() - gui_luc >= beat:
                body = {k: snap.get(k) for k in (*_LUONG_KHOA, "luc", "nguon", "cap_nhat_luc", "ly_do_nguon")}
                body["gui_luc"] = time.time()
                yield f"data: {json.dumps(body, ensure_ascii=False)}\n\n"
                cu, gui_luc = khoa, time.monotonic()
            await asyncio.sleep(tick)
        yield "event: het\ndata: {}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@data.get("/api/vi-mo")
def vi_mo(db: Db) -> dict:
    """Chỉ số vĩ mô, nhận định nhanh và bản tin vĩ mô đã lưu."""
    return web_market.macro(db)


@data.get("/api/xep-hang")
def xep_hang(db: Db) -> dict:
    """Xếp hạng VN100 theo upside của đợt định giá gần nhất và ứng viên tích sản."""
    return web_market.ranking(db)


@data.get("/api/lich-quyen")
def lich_quyen(db: Db) -> dict:
    """Lịch cổ tức và quyền mua VN100 sắp tới."""
    return web_market.upcoming(db)


def _in_universe(ma: str, db: Session) -> str:
    """Mã hợp lệ và có trong bảng `tickers`; dùng cho các route định giá (lát 2)."""
    ticker = _known(ma)
    if not web_valuation.known(db, ticker):
        raise HTTPException(status_code=404, detail="Không có mã này trong dữ liệu.")
    return ticker


@data.get("/api/co-phieu/{ma}/dinh-gia")
def dinh_gia(ma: TickerPath, db: Db) -> dict:
    """Kết quả định giá, cờ cảnh báo, giả định, WACC, kịch bản, độ nhạy, dự phóng."""
    return web_valuation.valuation(db, _in_universe(ma, db))


@data.get("/api/co-phieu/{ma}/tai-chinh")
def tai_chinh(ma: TickerPath, db: Db) -> dict:
    """Báo cáo tài chính lịch sử (tỷ đồng)."""
    return web_valuation.financials(db, _in_universe(ma, db))


@data.get("/api/co-phieu/{ma}/ctck")
def cong_ty_chung_khoan(ma: TickerPath, db: Db) -> dict:
    """So sánh với giá mục tiêu công ty chứng khoán và bản tổng hợp luận điểm đã lưu."""
    return web_valuation.consensus(db, _in_universe(ma, db))


@data.get("/api/co-phieu/{ma}/co-tuc")
def co_tuc(ma: TickerPath, db: Db) -> dict:
    """Sự kiện cổ tức, tăng vốn, quyền mua đã công bố."""
    return web_valuation.dividends(db, _in_universe(ma, db))


@data.get("/api/co-phieu/{ma}/ai")
def bao_cao_ai(ma: TickerPath, db: Db) -> dict:
    """Báo cáo AI gần nhất đã lưu; không sinh mới."""
    return web_valuation.ai_report(_in_universe(ma, db))


CwCode = Annotated[str, Path(pattern="^[A-Z0-9]{4,12}$")]
FundCode = Annotated[str, Path(pattern="^[A-Z0-9]{3,12}$")]
FutureCode = Annotated[str, Path(pattern="^VN(30|100)F[12][MQ]$")]


def _cw(path: str) -> dict:
    """JSON từ dịch vụ chứng quyền (lát 4); lỗi của dịch vụ thành mã HTTP và câu báo tương ứng."""
    try:
        return web_cw.fetch(path)
    except web_cw.CwServiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _kem_trang_chu(data: Any) -> Any:
    """Thêm `trang_chu` (D151): mã cho trang Hôm nay (ô Chứng quyền và khối Canh thị trường), tức nhóm Nên xem xét có
    hòa vốn dưới `web.home_cw_max_break_even_pct`. Các trường của dịch vụ chứng quyền giữ nguyên; tab Chứng quyền
    vẫn dùng đủ nhóm Nên xem xét theo 4 tiêu chí."""
    if isinstance(data, dict) and data.get("co"):
        nguong = load_defaults()["web"]["home_cw_max_break_even_pct"]
        data["trang_chu"] = {
            "hoa_von_duoi": nguong,
            "ma": web_cw.home_picks(data, nguong),
        }
    return data


@data.get("/api/chung-quyen")
def chung_quyen() -> dict:
    """Danh sách chứng quyền của lần quét mới nhất, số lượng theo nhóm, ngưỡng 4 tiêu chí; kèm `trang_chu` (D151)."""
    return _kem_trang_chu(_cw("/api/chung-quyen"))


@data.get("/api/chung-quyen/bay-gio")
def chung_quyen_truc_tiep() -> dict:
    """Bảng chứng quyền theo SỐ TRỰC TIẾP cùng một mốc giờ (D144): mọi dòng định giá lại theo 1 lượt bảng giá cả danh sách,
    số đếm theo nhóm và Lệch 20 phiên tính trên chính các số đó; dịch vụ nhớ chung 15 giây. Số lúc quét chỉ còn trong `quet`.
    Khai báo trước /{ma}: "bay-gio" không phải mã nên không được rơi vào route theo mã. Kèm `trang_chu` (D151): hòa vốn
    tính theo đúng số trực tiếp đó."""
    return _kem_trang_chu(_cw("/api/chung-quyen/bay-gio"))


@data.get("/api/chung-quyen/{ma}")
def chung_quyen_mot_ma(ma: CwCode) -> dict:
    """Số lúc quét của một chứng quyền, 4 tiêu chí, các chứng quyền cùng mã cơ sở."""
    return _cw(f"/api/chung-quyen/{ma}")


@data.get("/api/chung-quyen/{ma}/bay-gio")
def chung_quyen_bay_gio(ma: CwCode) -> dict:
    """Số TRỰC TIẾP của một chứng quyền (kết luận, giá, 4 tiêu chí cùng một mốc giờ), kèm số lúc quét để so (D143)."""
    return _cw(f"/api/chung-quyen/{ma}/bay-gio")


@data.get("/api/chung-quyen/{ma}/trang-cu")
def chung_quyen_trang_cu(ma: CwCode) -> dict:
    """Trang phân tích cũ của một chứng quyền (giá trực tiếp, nến, IV), HTML để nhúng."""
    return _cw(f"/api/trang-cu/cw/{ma}")


@data.get("/api/etf")
def quy_etf() -> dict:
    """Ba bảng ETF: chiết khấu so với NAV, chỉ số, tất cả quỹ."""
    return _cw("/api/etf")


@data.get("/api/etf/bay-gio")
def quy_etf_truc_tiep() -> dict:
    """Ba bảng ETF với các cột theo giá lấy từ 1 lượt SSI iBoard lúc này (D145); cột lịch sử, kỹ thuật giữ số lúc lập báo cáo và
    được liệt kê trong `cot_luc_bao_cao`. Dịch vụ nhớ chung 15 giây, cùng lượt với trang từng quỹ."""
    return _cw("/api/etf/bay-gio")


@data.get("/api/etf/{ma}/trang-cu")
def quy_etf_trang_cu(ma: FundCode) -> dict:
    """Trang phân tích cũ của một quỹ ETF, HTML để nhúng."""
    return _cw(f"/api/trang-cu/etf/{ma}")


@data.get("/api/phai-sinh")
def phai_sinh() -> dict:
    """Hợp đồng tương lai VN30, VN100: giá, basis, basis năm hóa, ký quỹ."""
    return _cw("/api/phai-sinh")


@data.get("/api/phai-sinh/{ma}/trang-cu")
def phai_sinh_trang_cu(ma: FutureCode) -> dict:
    """Trang phân tích cũ của một hợp đồng tương lai, HTML để nhúng."""
    return _cw(f"/api/trang-cu/phai-sinh/{ma}")


app.include_router(data)
app.include_router(web_user_routes.router)


class WebAssets(StaticFiles):
    """Khung web tĩnh, luôn kèm `Cache-Control: no-cache`.

    Không có tiêu đề này thì trình duyệt tự giữ app.js cũ một thời gian sau mỗi lần deploy, giao diện cũ gọi API
    mới (thấy thật 26/11/2026, D118). Tệp có ETag nên mỗi lần hỏi lại chỉ là một yêu cầu nhỏ trả 304.
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        # D140: tệp thư viện có phiên bản trong /vendor/ đệm vĩnh viễn trên trình duyệt; app.js/css vẫn no-cache
        full_path = str(args[0]) if args else ""
        if "/vendor/" in full_path:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


# tệp tĩnh của khung web (không có số liệu) thì ai cũng tải được, như các đường dẫn công khai ở Caddy
if WEB_DIR.is_dir():
    app.mount("/", WebAssets(directory=WEB_DIR, html=True), name="web")
