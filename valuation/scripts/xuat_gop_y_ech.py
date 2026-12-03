"""Đọc góp ý Hỏi Ếch theo khoảng ngày (D150 việc E; CHỈ ĐỌC).

  docker exec btinvest-web python -m valuation.scripts.xuat_gop_y_ech --tu 2026-12-01 --den 2026-12-07 [--dinh-dang csv] [--tom-tat]
"""

from __future__ import annotations

import sys

from valuation.scripts.xuat_nhat_ky_ech import main

if __name__ == "__main__":
    raise SystemExit(main(["--gop-y", *sys.argv[1:]]))
