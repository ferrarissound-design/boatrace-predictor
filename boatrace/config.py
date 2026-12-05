from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache"          # 生データ（コミットしない）
WORK = ROOT / "work"            # 取り込み後の学習用データ（コミットしない）
SITE = ROOT / "site"            # GitHub Pages に出すもの
DATA = SITE / "data"            # today.json / history / model.json
JST = ZoneInfo("Asia/Tokyo")

USER_AGENT = "boatrace-predictor/0.1 (+https://github.com/ferrarissound-design/boatrace-predictor)"
REQUEST_INTERVAL = 1.5  # 秒。連続アクセスの最小間隔

MBRACE = "https://www1.mbrace.or.jp/od2"
OFFICIAL = "https://www.boatrace.jp/owpc/pc/race"

VENUES = {
    1: "桐生", 2: "戸田", 3: "江戸川", 4: "平和島", 5: "多摩川", 6: "浜名湖",
    7: "蒲郡", 8: "常滑", 9: "津", 10: "三国", 11: "びわこ", 12: "住之江",
    13: "尼崎", 14: "鳴門", 15: "丸亀", 16: "児島", 17: "宮島", 18: "徳山",
    19: "下関", 20: "若松", 21: "芦屋", 22: "福岡", 23: "唐津", 24: "大村",
}
