#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tw_invest.py — 個人用台股資料蒐集工具（只用 Python 內建模組，免安裝套件）

資料來源
  * 證交所 OpenAPI  https://openapi.twse.com.tw/
      - 每日收盤行情         /v1/exchangeReport/STOCK_DAY_ALL
      - 本益比/殖利率/淨值比  /v1/exchangeReport/BWIBBU_ALL
      - 上市公司基本資料      /v1/opendata/t187ap03_L   （來源：公開資訊觀測站）
      - 每月營收             /v1/opendata/t187ap05_L   （來源：公開資訊觀測站）
      - 每日重大訊息          /v1/opendata/t187ap04_L   （來源：公開資訊觀測站）
  * Google News RSS（只存標題、連結、來源、時間，不存全文）

用法（Windows 可用 py 取代 python）
  python tw_invest.py update                 # 抓全部資料，存進 invest.db
  python tw_invest.py update --skip-news     # 不抓新聞
  python tw_invest.py report 2330            # 在終端機印出單一公司摘要
  python tw_invest.py export                 # 匯出 dashboard_data.json，給看板載入
  python tw_invest.py watch add 2454 3008    # 加入自選
  python tw_invest.py watch add 2603 --fetch # 加入並立刻抓資料、匯出
  python tw_invest.py watch remove 3008      # 移出自選
  python tw_invest.py watch list
  python tw_invest.py quote 2330 6488       # 查即時股價（盤中）
  python tw_invest.py snapshot               # 匯出全市場快照 docs/market.json
  python tw_invest.py holders                # 集保大戶/散戶持股 docs/holders.json
  python tw_invest.py serve                  # 開本機看板 http://127.0.0.1:8765/
                                             # 可直接在網頁新增/移除股票並抓資料

注意
  * 只涵蓋「上市」公司；上櫃公司要另外接櫃買中心 OpenAPI（tpex）。
  * 證交所資料是盤後資料，不是即時報價。
  * 本工具僅供個人研究，不構成投資建議。
"""

import argparse
import json
import re
import sqlite3
import ssl
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

# Windows 終端機印中文
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE_DIR = Path(__file__).resolve().parent
import os  # noqa: E402
# 資料庫位置：可用環境變數 TW_INVEST_DB 指定（GitHub Actions 用 data/invest.db）
DB_PATH = BASE_DIR / os.environ.get("TW_INVEST_DB", "invest.db")
# 若程式旁邊有 watchlist.txt，就以它為自選清單（方便在 GitHub 網頁上直接編輯）
WATCH_FILE = BASE_DIR / "watchlist.txt"
EXPORT_PATH = BASE_DIR / "dashboard_data.json"

DEFAULT_WATCHLIST = ["2330", "2317", "2454", "2412", "2881"]

TWSE = "https://openapi.twse.com.tw/v1"
ENDPOINTS = {
    "prices": f"{TWSE}/exchangeReport/STOCK_DAY_ALL",
    "valuation": f"{TWSE}/exchangeReport/BWIBBU_ALL",
    "profile": f"{TWSE}/opendata/t187ap03_L",
    "revenue": f"{TWSE}/opendata/t187ap05_L",
    "material": f"{TWSE}/opendata/t187ap04_L",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# 證交所產業別代碼
INDUSTRY = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維",
    "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙工業",
    "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業", "14": "建材營造",
    "15": "航運業", "16": "觀光餐旅", "17": "金融保險", "18": "貿易百貨",
    "20": "其他", "21": "化學工業", "22": "生技醫療", "23": "油電燃氣",
    "24": "半導體業", "25": "電腦及週邊設備業", "26": "光電業", "27": "通信網路業",
    "28": "電子零組件業", "29": "電子通路業", "30": "資訊服務業", "31": "其他電子業",
    "32": "文化創意業", "33": "農業科技業", "35": "綠能環保", "36": "數位雲端",
    "37": "運動休閒", "38": "居家生活",
}

# 簡單情緒字典（看板上用來標正/負面，之後可換成 AI 判斷）
POSITIVE = ["創新高", "成長", "大增", "獲利", "上修", "看好", "強勁", "擴產", "得標",
            "調升", "利多", "增加", "轉盈", "突破", "受惠", "買超", "新高"]
NEGATIVE = ["衰退", "下滑", "虧損", "下修", "看淡", "疲弱", "減產", "罰", "調降",
            "利空", "減少", "轉虧", "跌破", "賣超", "裁員", "停工", "違約", "新低"]


# ---------------------------------------------------------------- 網路
def _ssl_context():
    """證交所憑證在 Python 3.13+ 的嚴格檢查下可能失敗，這裡只關掉 X509_STRICT，
    其餘驗證（含主機名稱與憑證鏈）照常。"""
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


SSL_CTX = _ssl_context()


def http_get(url, retries=3, timeout=30):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                       "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"下載失敗：{url}\n  原因：{last}")


def get_json(url):
    raw = http_get(url)
    return json.loads(raw.decode("utf-8-sig"))


# ---------------------------------------------------------------- 工具
def norm_key(k):
    return re.sub(r"\s+", "", str(k))


def pick(row, *names):
    """欄位名稱容錯：忽略空白，先找完全相符，再找包含關係。"""
    nrow = {norm_key(k): v for k, v in row.items()}
    for n in names:
        v = nrow.get(norm_key(n))
        if v not in (None, ""):
            return str(v).strip()
    for n in names:
        nn = norm_key(n)
        for k, v in nrow.items():
            if nn in k and v not in (None, ""):
                return str(v).strip()
    return None


def num(v):
    if v is None:
        return None
    s = str(v).replace(",", "").replace("%", "").strip()
    if s in ("", "-", "--", "N/A", "X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def roc_to_iso(s):
    """民國日期（1131204 / 113/12/04 / 11312）轉西元字串。"""
    if not s:
        return None
    d = re.sub(r"\D", "", str(s))
    try:
        if len(d) == 7:
            return f"{int(d[:3]) + 1911}-{d[3:5]}-{d[5:7]}"
        if len(d) == 5:
            return f"{int(d[:3]) + 1911}-{d[3:5]}"
        if len(d) == 8:
            return f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    except ValueError:
        pass
    return str(s)


def sentiment(text):
    p = sum(w in text for w in POSITIVE)
    n = sum(w in text for w in NEGATIVE)
    return "pos" if p > n else "neg" if n > p else "neu"


# ---------------------------------------------------------------- 資料庫
SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist (code TEXT PRIMARY KEY, added_at TEXT);
CREATE TABLE IF NOT EXISTS company (
  code TEXT PRIMARY KEY, name TEXT, short_name TEXT, industry TEXT,
  chairman TEXT, founded TEXT, listed TEXT, capital REAL, website TEXT,
  updated_at TEXT);
CREATE TABLE IF NOT EXISTS price (
  code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
  change REAL, volume REAL, value REAL, PRIMARY KEY (code, date));
CREATE TABLE IF NOT EXISTS valuation (
  code TEXT, date TEXT, pe REAL, yield REAL, pb REAL, PRIMARY KEY (code, date));
CREATE TABLE IF NOT EXISTS revenue (
  code TEXT, ym TEXT, revenue REAL, last_month REAL, last_year REAL,
  mom REAL, yoy REAL, ytd REAL, ytd_yoy REAL, PRIMARY KEY (code, ym));
CREATE TABLE IF NOT EXISTS material (
  code TEXT, date TEXT, time TEXT, subject TEXT, detail TEXT,
  PRIMARY KEY (code, date, time, subject));
CREATE TABLE IF NOT EXISTS holders (
  code TEXT, date TEXT, big1000 REAL, big400 REAL, small10 REAL, people INTEGER,
  PRIMARY KEY (code, date));
CREATE TABLE IF NOT EXISTS news (
  code TEXT, link TEXT, title TEXT, source TEXT, published TEXT,
  sentiment TEXT, fetched_at TEXT, PRIMARY KEY (code, link));
"""


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    if not con.execute("SELECT 1 FROM watchlist LIMIT 1").fetchone():
        now = datetime.now().isoformat(timespec="seconds")
        con.executemany("INSERT INTO watchlist VALUES (?,?)",
                        [(c, now) for c in DEFAULT_WATCHLIST])
        con.commit()
    return con


def read_watch_file():
    codes = []
    for line in WATCH_FILE.read_text(encoding="utf-8").splitlines():
        c = line.split("#", 1)[0].strip().upper()
        if c and re.match(r"^[0-9A-Z]{4,6}$", c) and c not in codes:
            codes.append(c)
    return codes


def write_watch_file(codes):
    head = "# 自選清單：一行一個股票代碼，# 後面是註解\n"
    WATCH_FILE.write_text(head + "\n".join(sorted(codes)) + "\n", encoding="utf-8")


def watchlist(con):
    if WATCH_FILE.exists():  # 檔案為準，同步到資料庫
        codes = read_watch_file()
        now = datetime.now().isoformat(timespec="seconds")
        con.execute("DELETE FROM watchlist WHERE code NOT IN (%s)"
                    % ",".join("?" * len(codes)) if codes else "DELETE FROM watchlist",
                    codes)
        con.executemany("INSERT OR IGNORE INTO watchlist VALUES (?,?)",
                        [(c, now) for c in codes])
        con.commit()
    return [r["code"] for r in con.execute("SELECT code FROM watchlist ORDER BY code")]


# ---------------------------------------------------------------- 蒐集
def fetch_prices(con, codes, today):
    rows = get_json(ENDPOINTS["prices"])
    n = 0
    for r in rows:
        code = pick(r, "Code", "證券代號")
        if code not in codes:
            continue
        date = roc_to_iso(pick(r, "Date", "日期")) or today
        con.execute("INSERT OR REPLACE INTO price VALUES (?,?,?,?,?,?,?,?,?)", (
            code, date,
            num(pick(r, "OpeningPrice", "開盤價")),
            num(pick(r, "HighestPrice", "最高價")),
            num(pick(r, "LowestPrice", "最低價")),
            num(pick(r, "ClosingPrice", "收盤價")),
            num(pick(r, "Change", "漲跌價差")),
            num(pick(r, "TradeVolume", "成交股數")),
            num(pick(r, "TradeValue", "成交金額")),
        ))
        n += 1
    return n


def fetch_valuation(con, codes, today):
    rows = get_json(ENDPOINTS["valuation"])
    n = 0
    for r in rows:
        code = pick(r, "Code", "證券代號")
        if code not in codes:
            continue
        date = roc_to_iso(pick(r, "Date", "日期")) or today
        con.execute("INSERT OR REPLACE INTO valuation VALUES (?,?,?,?,?)", (
            code, date,
            num(pick(r, "PEratio", "本益比")),
            num(pick(r, "DividendYield", "殖利率(%)", "殖利率")),
            num(pick(r, "PBratio", "股價淨值比")),
        ))
        n += 1
    return n


def fetch_profile(con, codes, now):
    rows = get_json(ENDPOINTS["profile"])
    n = 0
    for r in rows:
        code = pick(r, "公司代號")
        if code not in codes:
            continue
        con.execute("INSERT OR REPLACE INTO company VALUES (?,?,?,?,?,?,?,?,?,?)", (
            code,
            pick(r, "公司名稱"),
            pick(r, "公司簡稱"),
            INDUSTRY.get(pick(r, "產業別") or "", pick(r, "產業別")),
            pick(r, "董事長"),
            roc_to_iso(pick(r, "成立日期")),
            roc_to_iso(pick(r, "上市日期")),
            num(pick(r, "實收資本額")),
            pick(r, "網址"),
            now,
        ))
        n += 1
    return n


def fetch_revenue(con, codes):
    rows = get_json(ENDPOINTS["revenue"])
    n = 0
    for r in rows:
        code = pick(r, "公司代號")
        if code not in codes:
            continue
        con.execute("INSERT OR REPLACE INTO revenue VALUES (?,?,?,?,?,?,?,?,?)", (
            code,
            roc_to_iso(pick(r, "資料年月")),
            num(pick(r, "營業收入-當月營收", "當月營收")),
            num(pick(r, "營業收入-上月營收", "上月營收")),
            num(pick(r, "營業收入-去年當月營收", "去年當月營收")),
            num(pick(r, "營業收入-上月比較增減(%)", "上月比較增減")),
            num(pick(r, "營業收入-去年同月增減(%)", "去年同月增減")),
            num(pick(r, "累計營業收入-當月累計營收", "當月累計營收")),
            num(pick(r, "累計營業收入-前期比較增減(%)", "前期比較增減")),
        ))
        n += 1
    return n


def fetch_material(con, codes):
    rows = get_json(ENDPOINTS["material"])
    n = 0
    for r in rows:
        code = pick(r, "公司代號")
        if code not in codes:
            continue
        con.execute("INSERT OR REPLACE INTO material VALUES (?,?,?,?,?)", (
            code,
            roc_to_iso(pick(r, "發言日期", "出表日期")),
            pick(r, "發言時間") or "",
            pick(r, "主旨") or "",
            pick(r, "說明") or "",
        ))
        n += 1
    return n


def fetch_news(con, code, name, now, limit=20):
    q = f"{name} {code}" if name else code
    url = ("https://news.google.com/rss/search?"
           + urllib.parse.urlencode({"q": q, "hl": "zh-TW", "gl": "TW",
                                     "ceid": "TW:zh-Hant"}))
    root = ET.fromstring(http_get(url))
    n = 0
    for item in root.iter("item"):
        if n >= limit:
            break
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        source = (item.findtext("source") or "").strip()
        pub = item.findtext("pubDate")
        try:
            pub = parsedate_to_datetime(pub).astimezone().isoformat(timespec="minutes")
        except Exception:  # noqa: BLE001
            pass
        # Google News 標題常帶「 - 媒體名」，拿掉
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        con.execute("INSERT OR IGNORE INTO news VALUES (?,?,?,?,?,?,?)",
                    (code, link, title, source, pub, sentiment(title), now))
        n += 1
    return n


def cmd_update(args):
    run_update(skip_news=args.skip_news)


def run_update(only=None, skip_news=False, log=print):
    """抓資料。only=None 代表整個自選清單；給一組代碼則只抓那幾檔。"""
    con = db()
    codes = set(only) if only else set(watchlist(con))
    now = datetime.now().isoformat(timespec="seconds")
    today = now[:10]
    print = log  # noqa: A001  讓 serve 模式可以收集訊息
    print(f"抓取：{', '.join(sorted(codes))}")

    steps = [
        ("公司基本資料", lambda: fetch_profile(con, codes, now)),
        ("收盤行情", lambda: fetch_prices(con, codes, today)),
        ("本益比/殖利率/淨值比", lambda: fetch_valuation(con, codes, today)),
        ("月營收", lambda: fetch_revenue(con, codes)),
        ("重大訊息", lambda: fetch_material(con, codes)),
    ]
    for label, fn in steps:
        try:
            print(f"  {label}：{fn()} 筆")
        except Exception as e:  # noqa: BLE001
            print(f"  {label}：失敗 → {e}")
        con.commit()

    found = {r["code"] for r in con.execute(
        "SELECT code FROM company UNION SELECT code FROM price")}
    missing = sorted(codes - found)
    if missing:
        print(f"  ⚠ 上市資料裡找不到：{', '.join(missing)}（可能是上櫃股票或代碼打錯）")

    if not skip_news:
        names = {r["code"]: (r["short_name"] or r["name"])
                 for r in con.execute("SELECT code, short_name, name FROM company")}
        for code in sorted(codes):
            try:
                c = fetch_news(con, code, names.get(code), now)
                print(f"  新聞 {code}：{c} 則")
            except Exception as e:  # noqa: BLE001
                print(f"  新聞 {code}：失敗 → {e}")
            con.commit()
            time.sleep(1)  # 別打太快
    print(f"完成，資料庫：{DB_PATH}")
    con.close()


# ---------------------------------------------------------------- 輸出
def company_bundle(con, code):
    one = lambda sql: con.execute(sql, (code,)).fetchone()  # noqa: E731
    allr = lambda sql: [dict(r) for r in con.execute(sql, (code,))]  # noqa: E731
    comp = one("SELECT * FROM company WHERE code=?")
    return {
        "code": code,
        "company": dict(comp) if comp else {"code": code},
        "prices": allr("SELECT date, open, high, low, close, change, volume "
                       "FROM price WHERE code=? ORDER BY date"),
        "valuation": allr("SELECT date, pe, yield, pb FROM valuation "
                          "WHERE code=? ORDER BY date"),
        "revenue": allr("SELECT ym, revenue, mom, yoy, ytd, ytd_yoy FROM revenue "
                        "WHERE code=? ORDER BY ym"),
        "material": allr("SELECT date, time, subject, detail FROM material "
                         "WHERE code=? ORDER BY date DESC, time DESC LIMIT 30"),
        "news": allr("SELECT title, link, source, published, sentiment FROM news "
                     "WHERE code=? ORDER BY published DESC LIMIT 40"),
    }


def build_export():
    con = db()
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "TWSE OpenAPI + Google News RSS",
        "stocks": [company_bundle(con, c) for c in watchlist(con)],
    }
    con.close()
    return out


def cmd_export(args):
    out = build_export()
    path = (BASE_DIR / args.out) if args.out else EXPORT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已匯出 {len(out['stocks'])} 檔 → {path}")


def fmt(v, d=2, suffix=""):
    return "—" if v is None else f"{v:,.{d}f}{suffix}"


def cmd_report(args):
    con = db()
    b = company_bundle(con, args.code)
    c = b["company"]
    print(f"\n=== {args.code} {c.get('short_name') or c.get('name') or ''} "
          f"（{c.get('industry') or '產業未知'}）===")
    if b["prices"]:
        p = b["prices"][-1]
        print(f"收盤 {fmt(p['close'])}  漲跌 {fmt(p['change'])}  日期 {p['date']}")
    if b["valuation"]:
        v = b["valuation"][-1]
        print(f"本益比 {fmt(v['pe'])}  殖利率 {fmt(v['yield'], 2, '%')}  "
              f"淨值比 {fmt(v['pb'])}")
    if b["revenue"]:
        r = b["revenue"][-1]
        print(f"月營收 {r['ym']}：{fmt(r['revenue'], 0)} 千元  "
              f"月增 {fmt(r['mom'], 2, '%')}  年增 {fmt(r['yoy'], 2, '%')}")
    if b["material"]:
        print("\n近期重大訊息：")
        for m in b["material"][:5]:
            print(f"  {m['date']} {m['subject'][:60]}")
    if b["news"]:
        mark = {"pos": "＋", "neg": "－", "neu": "　"}
        print("\n近期新聞：")
        for n in b["news"][:10]:
            print(f"  {mark.get(n['sentiment'], '　')} {(n['published'] or '')[:10]} "
                  f"{n['title'][:60]}（{n['source']}）")
    print()


CODE_RE = re.compile(r"^[0-9A-Z]{4,6}$")


def change_watch(action, codes):
    """新增/移除自選。回傳 (目前清單, 不合格的代碼)。"""
    codes = [str(c).strip().upper() for c in codes]
    bad = [c for c in codes if not CODE_RE.match(c)]
    good = [c for c in codes if CODE_RE.match(c)]
    con = db()
    now = datetime.now().isoformat(timespec="seconds")
    if action == "add":
        con.executemany("INSERT OR IGNORE INTO watchlist VALUES (?,?)",
                        [(c, now) for c in good])
    elif action == "remove":
        con.executemany("DELETE FROM watchlist WHERE code=?", [(c,) for c in good])
    con.commit()
    if WATCH_FILE.exists():  # 檔案模式：同步寫回 watchlist.txt
        cur = read_watch_file()
        if action == "add":
            cur += [c for c in good if c not in cur]
        elif action == "remove":
            cur = [c for c in cur if c not in good]
        write_watch_file(cur)
    wl = watchlist(con)
    con.close()
    return wl, bad


def cmd_watch(args):
    wl, bad = change_watch(args.action, args.codes)
    if bad:
        print("略過格式不對的代碼：" + ", ".join(bad))
    print("自選清單：" + ", ".join(wl))
    if args.action == "add" and args.codes:
        good = [c.strip().upper() for c in args.codes if c.strip().upper() not in bad]
        if args.fetch and good:
            run_update(only=good, skip_news=args.skip_news)
            cmd_export(argparse.Namespace(out=None))
        elif not args.fetch:
            print("提示：加上 --fetch 會順便抓資料並匯出，或另外執行 update")


# ---------------------------------------------------------------- 全市場快照
def build_snapshot():
    """所有上市股票/ETF 的最新一筆資料（不存資料庫），讓 App 新增任何代碼都有基本面。"""
    snap = {}

    def ent(code):
        return snap.setdefault(code, {})

    for r in get_json(ENDPOINTS["prices"]):
        code = pick(r, "Code", "證券代號")
        if not code:
            continue
        e = ent(code)
        e["n"] = pick(r, "Name", "證券名稱")
        e["d"] = roc_to_iso(pick(r, "Date", "日期"))
        e["c"] = num(pick(r, "ClosingPrice", "收盤價"))
        e["ch"] = num(pick(r, "Change", "漲跌價差"))
    for r in get_json(ENDPOINTS["valuation"]):
        code = pick(r, "Code", "證券代號")
        if code:
            e = ent(code)
            e["pe"] = num(pick(r, "PEratio", "本益比"))
            e["y"] = num(pick(r, "DividendYield", "殖利率(%)", "殖利率"))
            e["pb"] = num(pick(r, "PBratio", "股價淨值比"))
    for r in get_json(ENDPOINTS["profile"]):
        code = pick(r, "公司代號")
        if code:
            e = ent(code)
            e["n"] = pick(r, "公司簡稱") or e.get("n")
            ind = pick(r, "產業別") or ""
            e["i"] = INDUSTRY.get(ind, ind)
    for r in get_json(ENDPOINTS["revenue"]):
        code = pick(r, "公司代號")
        if code:
            e = ent(code)
            e["ym"] = roc_to_iso(pick(r, "資料年月"))
            e["rv"] = num(pick(r, "營業收入-當月營收", "當月營收"))
            e["yoy"] = num(pick(r, "營業收入-去年同月增減(%)", "去年同月增減"))
            e["mom"] = num(pick(r, "營業收入-上月比較增減(%)", "上月比較增減"))
    # 上櫃股票（櫃買中心 OpenAPI）：補名稱與收盤，讓 App 可以用中文名稱搜尋
    try:
        for r in get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"):
            code = pick(r, "SecuritiesCompanyCode", "Code", "代號", "證券代號")
            name = pick(r, "CompanyName", "Name", "名稱", "證券名稱")
            if not code or not name or code in snap or not re.match(r"^[0-9A-Z]{4,6}$", code):
                continue
            snap[code] = {"n": name, "x": "otc", "c": num(pick(r, "Close", "收盤")),
                          "ch": num(pick(r, "Change", "漲跌"))}
    except Exception as e:  # noqa: BLE001
        print(f"  上櫃名單讀取失敗（不影響其他資料）：{e}")
    # 拿掉空值縮小檔案
    snap = {k: {kk: vv for kk, vv in v.items() if vv is not None} for k, v in snap.items()}
    return {"generated_at": datetime.now().isoformat(timespec="seconds"), "stocks": snap}


def cmd_snapshot(args):
    out = build_snapshot()
    path = BASE_DIR / args.out
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"全市場快照 {len(out['stocks'])} 檔 → {path}")


# ---------------------------------------------------------------- 集保股權分散
TDCC_URL = "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5"


def parse_tdcc(raw):
    """集保股權分散表（每週）。持股分級：1=1-999 股、2=1-5 張、3=5-10 張、…、
    12=400-600 張、13=600-800 張、14=800-1000 張、15=1000 張以上、16=差異調整、17=合計。
    回傳 {代碼: (日期, 千張大戶%, 400張以上%, 10張以下%, 股東人數)}"""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("big5", errors="replace")
    acc = {}
    for line in text.splitlines()[1:]:
        f = [x.strip() for x in line.split(",")]
        if len(f) < 6 or not re.match(r"^(\d{4}|00\d{2,4}[A-Z]?)$", f[1]):  # 股票與 ETF，略過權證
            continue
        try:
            lv, people, pct = int(f[2]), int(f[3] or 0), float(f[5] or 0)
        except ValueError:
            continue
        a = acc.setdefault(f[1], {"d": f[0], "b1k": 0.0, "b400": 0.0, "s10": 0.0, "people": 0})
        if lv == 15:
            a["b1k"] += pct
        if 12 <= lv <= 15:
            a["b400"] += pct
        if 1 <= lv <= 3:
            a["s10"] += pct
        if lv == 17:
            a["people"] = people
    return {c: (f"{a['d'][:4]}-{a['d'][4:6]}-{a['d'][6:8]}", round(a["b1k"], 2), round(a["b400"], 2),
                round(a["s10"], 2), a["people"]) for c, a in acc.items() if a["people"]}


def focus_codes(con):
    codes = set(watchlist(con))
    cf = BASE_DIR / "docs" / "concepts.json"
    if cf.exists():
        try:
            for c in json.loads(cf.read_text(encoding="utf-8")).get("concepts", []):
                codes.update(s.get("code", "") for s in c.get("stocks", []))
        except Exception:  # noqa: BLE001
            pass
    return codes


def cmd_holders(args):
    rows = parse_tdcc(http_get(TDCC_URL, timeout=90))
    if not rows:
        sys.exit("集保資料解析失敗")
    con = db()
    con.executemany("INSERT OR REPLACE INTO holders VALUES (?,?,?,?,?,?)",
                    [(c, *v) for c, v in rows.items()])
    con.commit()
    date = next(iter(rows.values()))[0]
    hist = {}
    for c in sorted(focus_codes(con)):
        r = con.execute("SELECT date,big1000,big400,small10,people FROM holders WHERE code=? "
                        "ORDER BY date DESC LIMIT 26", (c,)).fetchall()
        if r:
            hist[c] = [list(x) for x in reversed(r)]
    out = {"date": date, "levels": "千張大戶=1000張以上；大戶=400張以上；散戶=10張以下（占集保股數%）",
           "hist": hist, "latest": {c: list(v[1:]) for c, v in rows.items()}}
    path = BASE_DIR / args.out
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    con.close()
    print(f"集保股權分散 {date}：{len(rows)} 檔，歷史 {len(hist)} 檔 → {path}")


# ---------------------------------------------------------------- 籌碼（FinMind）
def finmind(dataset, code, days):
    start = (datetime.now() - __import__("datetime").timedelta(days=days)).strftime("%Y-%m-%d")
    url = ("https://api.finmindtrade.com/api/v4/data?"
           + urllib.parse.urlencode({"dataset": dataset, "data_id": code, "start_date": start}))
    tok = os.environ.get("FINMIND_TOKEN")
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Authorization": f"Bearer {tok}"} if tok else {})})
    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as r:
        j = json.loads(r.read().decode("utf-8"))
    if j.get("status") != 200:
        raise RuntimeError(f"FinMind {j.get('msg')}")
    return j.get("data") or []


def chips_data(code):
    if not CODE_RE.match(code):
        raise ValueError("code 參數格式：2330")
    out, errs = {"code": code, "inst": [], "margin": []}, []
    try:
        days = {}
        for x in finmind("TaiwanStockInstitutionalInvestorsBuySell", code, 50):
            d = days.setdefault(x["date"], [0.0, 0.0, 0.0])
            net = ((x.get("buy") or 0) - (x.get("sell") or 0)) / 1000
            n = x.get("name")
            d[0 if n in ("Foreign_Investor", "Foreign_Dealer_Self") else 1 if n == "Investment_Trust" else 2] += net
        out["inst"] = [[k, *[round(v) for v in days[k]]] for k in sorted(days)]
    except Exception as e:  # noqa: BLE001
        errs.append(str(e))
    try:
        rows = sorted(finmind("TaiwanStockMarginPurchaseShortSale", code, 120), key=lambda x: x["date"])
        out["margin"] = [[x["date"], x.get("MarginPurchaseTodayBalance"), x.get("ShortSaleTodayBalance"),
                          (x.get("MarginPurchaseTodayBalance") or 0) - (x.get("MarginPurchaseYesterdayBalance") or 0),
                          (x.get("ShortSaleTodayBalance") or 0) - (x.get("ShortSaleYesterdayBalance") or 0)] for x in rows]
    except Exception as e:  # noqa: BLE001
        errs.append(str(e))
    if errs and not out["inst"] and not out["margin"]:
        raise RuntimeError("；".join(errs))
    out["errors"] = errs
    return out


def revenue_data(code):
    """近 6 年月營收：[年月, 營收(千元), 年增%, 月增%]"""
    if not CODE_RE.match(code):
        raise ValueError("code 參數格式：2330")
    m = {}
    for x in finmind("TaiwanStockMonthRevenue", code, 6 * 366 + 60):
        if x.get("revenue_year") and x.get("revenue_month"):
            m[f"{x['revenue_year']}-{int(x['revenue_month']):02d}"] = (x.get("revenue") or 0) / 1000
    rows = []
    for k in sorted(m):
        y, mo = map(int, k.split("-"))
        ly = m.get(f"{y - 1}-{mo:02d}")
        pm = m.get(f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}")
        rows.append([k, round(m[k]), round((m[k] / ly - 1) * 100, 2) if ly else None,
                     round((m[k] / pm - 1) * 100, 2) if pm else None])
    return {"code": code, "rows": rows}


def define_term(q):
    """名詞的網路解釋（維基百科中文版，轉為台灣正體）。"""
    q = q.strip()[:40]
    hdr = {"User-Agent": "tw-invest-app/1.0 (personal stock dashboard)", "Accept-Language": "zh-TW"}

    def summary(title):
        url = "https://zh.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_"))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=20, context=SSL_CTX) as r:
                j = json.loads(r.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None
        if not j.get("extract") or j.get("type") == "disambiguation":
            return None
        return {"title": j.get("title"), "extract": j["extract"],
                "url": ((j.get("content_urls") or {}).get("desktop") or {}).get("page", "")}

    wiki, err = summary(q), None
    if not wiki:
        try:
            url = "https://zh.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
                {"action": "query", "list": "search", "srsearch": q, "srlimit": 3, "format": "json"})
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=20, context=SSL_CTX) as r:
                for t in [x["title"] for x in json.loads(r.read().decode("utf-8"))["query"]["search"]]:
                    wiki = summary(t)
                    if wiki:
                        break
        except Exception as e:  # noqa: BLE001
            err = str(e)
    return {"q": q, "wiki": wiki, "error": err}


def futures_data():
    """台指期即時報價＋當前時段（日盤／夜盤）分鐘走勢，來源鉅亨網。"""
    sym = "TWF:TXF:FUTURES"

    def get(u):
        req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "application/json",
                                                 "Referer": "https://www.cnyes.com/"})
        with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as r:
            return json.loads(r.read().decode("utf-8")).get("data")

    q = ch = None
    try:
        q = (get("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/" + sym) or [None])[0]
    except Exception:  # noqa: BLE001
        pass
    try:
        ch = get("https://ws.api.cnyes.com/ws/api/v1/charting/history?"
                 + urllib.parse.urlencode({"resolution": 1, "symbol": sym, "quote": 1}))
    except Exception:  # noqa: BLE001
        pass
    if not q and not ch:
        raise RuntimeError("台指期資料讀取失敗")
    q = q or (ch or {}).get("quote") or {}

    def n(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    pts = []
    if ch and isinstance(ch.get("t"), list):
        for i, t in enumerate(ch["t"]):
            c = n((ch.get("c") or [None] * (i + 1))[i])
            if c is not None:
                pts.append([t, c, n((ch.get("v") or [0] * (i + 1))[i]) or 0])
    pts.sort(key=lambda x: x[0])
    return {"name": q.get("200009") or "台指期", "price": n(q.get("6")), "change": n(q.get("11")),
            "pct": n(q.get("56")), "high": n(q.get("12")), "low": n(q.get("13")), "open": n(q.get("19")),
            "ref": n(q.get("21")), "limitUp": n(q.get("75")), "limitDown": n(q.get("76")),
            "volume": n(q.get("200013")), "time": n(q.get("200007")),
            "sessions": q.get("800003") or (ch or {}).get("session") or [],
            "chartSessions": (ch or {}).get("session") or [], "points": pts}


def fundamentals_data(code):
    """季財報（EPS、利潤率、ROE 年化、負債比）＋股利紀錄。"""
    if not CODE_RE.match(code):
        raise ValueError("code 參數格式：2330")
    errs = []

    def safe(ds, days):
        try:
            return finmind(ds, code, days)
        except Exception as e:  # noqa: BLE001
            errs.append(str(e))
            return []
    fs, bs = safe("TaiwanStockFinancialStatements", 6 * 366 + 120), safe("TaiwanStockBalanceSheet", 6 * 366 + 120)
    dv = safe("TaiwanStockDividend", 8 * 366)
    by, eq = {}, {}
    for x in fs:
        by.setdefault(x["date"], {})[x["type"]] = x["value"]
    for x in bs:
        if x["type"] in ("EquityAttributableToOwnersOfParent", "Liabilities", "TotalAssets"):
            eq.setdefault(x["date"], {})[x["type"]] = x["value"]
    pct = lambda a, b: round(a / b * 100, 2) if a is not None and b else None  # noqa: E731
    dates, quarters = sorted(by), []
    for i, d in enumerate(dates):
        r, e = by[d], eq.get(d, {})
        pe = eq.get(dates[i - 1], {}) if i else {}
        a1, a0 = e.get("EquityAttributableToOwnersOfParent"), pe.get("EquityAttributableToOwnersOfParent")
        avg = (a1 + a0) / 2 if a1 and a0 else a1
        ni, rev = r.get("IncomeAfterTaxes"), r.get("Revenue")
        y, mo = map(int, d.split("-")[:2])
        quarters.append({"date": d, "q": f"{y}Q{(mo + 2) // 3}", "eps": r.get("EPS"), "rev": rev, "ni": ni,
                         "gm": pct(r.get("GrossProfit"), rev), "om": pct(r.get("OperatingIncome"), rev),
                         "nm": pct(ni, rev), "roe": round(ni / avg * 400, 2) if ni is not None and avg else None,
                         "debt": pct(e.get("Liabilities"), e.get("TotalAssets"))})
    divs = []
    for x in dv:
        cash = (x.get("CashEarningsDistribution") or 0) + (x.get("CashStatutorySurplus") or 0)
        stock = (x.get("StockEarningsDistribution") or 0) + (x.get("StockStatutorySurplus") or 0)
        if cash or stock:
            divs.append({"period": x.get("year", ""), "date": x.get("date"), "cash": round(cash, 4), "stock": round(stock, 4),
                         "exDate": x.get("CashExDividendTradingDate") or x.get("StockExDividendTradingDate") or "",
                         "payDate": x.get("CashDividendPaymentDate") or ""})
    divs.sort(key=lambda x: x["exDate"] or x["date"], reverse=True)
    return {"code": code, "quarters": quarters, "dividends": divs, "errors": errs}


def txoi_data():
    by = {}
    for x in finmind("TaiwanFuturesInstitutionalInvestors", "TX", 120):
        d = by.setdefault(x["date"], [None, None, None])
        net = (x.get("long_open_interest_balance_volume") or 0) - (x.get("short_open_interest_balance_volume") or 0)
        i = {"外資": 0, "投信": 1, "自營商": 2}.get(x.get("institutional_investors"))
        if i is not None:
            d[i] = net
    return {"rows": [[k, *by[k]] for k in sorted(by)]}


def adr_data():
    def series(sym):
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?"
               + urllib.parse.urlencode({"range": "6mo", "interval": "1d"}))
        res = json.loads(http_get(url, retries=1).decode("utf-8"))["chart"]["result"][0]
        m, off = res.get("meta") or {}, (res.get("meta") or {}).get("gmtoffset", 0)
        cl = res["indicators"]["quote"][0].get("close") or []
        pts = {datetime.utcfromtimestamp(t + off).strftime("%Y-%m-%d"): c
               for t, c in zip(res.get("timestamp") or [], cl) if c is not None}
        return m.get("regularMarketPrice"), pts
    (pa, A), (pf, F), (pt, T) = series("TSM"), series("TWD=X"), series("2330.TW")
    fxd, hist = sorted(F), []
    for d in sorted(A):
        if d not in T:
            continue
        r = None
        for k in fxd:
            if k <= d:
                r = F[k]
            else:
                break
        if r:
            imp = A[d] * r / 5
            hist.append([d, round((imp / T[d] - 1) * 100, 2), A[d], round(imp, 2), T[d]])
    now = {"tsm": pa, "fx": pf, "tw": pt}
    if pa and pf and pt:
        now["implied"] = round(pa * pf / 5, 2)
        now["premium"] = round((now["implied"] / pt - 1) * 100, 2)
    return {"now": now, "hist": hist}


# ---------------------------------------------------------------- 即時報價
def _first(s):
    return num(str(s).split("_")[0]) if s else None


def realtime_quotes(codes):
    """向證交所即時報價系統查詢（上市、上櫃都試），盤中約有數秒延遲。"""
    codes = [c for c in codes if CODE_RE.match(c)][:60]
    if not codes:
        return {}
    ex = "|".join(f"{m}_{c}.tw" for c in codes for m in ("tse", "otc"))
    url = ("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?"
           + urllib.parse.urlencode({"ex_ch": ex, "json": 1, "delay": 0,
                                     "_": int(time.time() * 1000)}))
    data = json.loads(http_get(url).decode("utf-8"))
    out = {}
    for m in data.get("msgArray", []):
        code = str(m.get("c", "")).strip()
        if not code or code in out:
            continue
        z = num(m.get("z"))
        z = z if z and z > 0 else None
        last = z or _first(m.get("b")) or _first(m.get("a"))
        prev = num(m.get("y"))
        d = m.get("d") or ""
        out[code] = {
            "name": m.get("n", ""), "ex": m.get("ex", ""), "price": last, "prev": prev,
            "change": round(last - prev, 2) if last and prev else None,
            "open": num(m.get("o")), "high": num(m.get("h")), "low": num(m.get("l")),
            "volume": num(m.get("v")), "time": m.get("t", ""),
            "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else "",
            "traded": z is not None,
        }
    return out


CHART_RANGES = {"1d": ("1d", "1m"), "5d": ("5d", "5m"), "3mo": ("1y", "1d"),
                "6mo": ("1y", "1d"), "1y": ("2y", "1d"), "5y": ("10y", "1wk"),
                "d": ("5y", "1d"), "w": ("10y", "1wk"), "mo": ("max", "1mo"),
                "m1": ("5d", "1m"), "m5": ("1mo", "5m"), "m15": ("60d", "15m"), "m30": ("60d", "30m"), "m60": ("6mo", "60m")}


def yahoo_chart(code, rng):
    """走勢/K 線資料（Yahoo Finance 非官方介面）。上市 .TW、上櫃 .TWO。"""
    if not CODE_RE.match(code) or rng not in CHART_RANGES:
        raise ValueError("參數：code=2330&range=1d|5d|3mo|6mo|1y|5y")
    yr, interval = CHART_RANGES[rng]
    for sfx in (".TW", ".TWO"):
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{sfx}?"
               + urllib.parse.urlencode({"range": yr, "interval": interval,
                                         "includePrePost": "false"}))
        try:
            j = json.loads(http_get(url, retries=1).decode("utf-8"))
        except Exception:  # noqa: BLE001  404 = 代碼不在這個市場
            continue
        res = ((j.get("chart") or {}).get("result") or [None])[0]
        if not res or not res.get("timestamp"):
            continue
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        pts = []
        for i, t in enumerate(res["timestamp"]):
            c = (q.get("close") or [None] * (i + 1))[i]
            if c is None:
                continue
            g = lambda k: (q.get(k) or [None] * (i + 1))[i]  # noqa: E731
            pts.append([t, round(g("open") or c, 2), round(g("high") or c, 2),
                        round(g("low") or c, 2), round(c, 2), g("volume") or 0])
        if pts:
            m = res.get("meta") or {}
            return {"code": code, "symbol": code + sfx, "range": rng, "interval": interval,
                    "prevClose": m.get("chartPreviousClose") or m.get("previousClose"),
                    "gmtoffset": m.get("gmtoffset", 28800), "points": pts}
    raise RuntimeError("查無這個代碼的走勢資料")


def news_search(q, limit=20):
    """新聞搜尋：先試 Google 新聞，失敗或沒結果改用 Bing 新聞。"""
    try:
        items = _google_news(q, limit)
        if items:
            return items
    except Exception:  # noqa: BLE001
        pass
    url = ("https://www.bing.com/news/search?"
           + urllib.parse.urlencode({"q": q[:60], "format": "rss", "cc": "TW", "setlang": "zh-Hant"}))
    root = ET.fromstring(http_get(url))
    out = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        real = urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("url", [""])[0]
        src = ""
        for ch in item:
            if ch.tag.endswith("Source"):
                src = (ch.text or "").strip()
        try:
            pub = parsedate_to_datetime(item.findtext("pubDate")).isoformat()
        except Exception:  # noqa: BLE001
            pub = ""
        out.append({"title": (item.findtext("title") or "").strip(),
                    "link": real if real.startswith("http") else link, "source": src, "published": pub})
        if len(out) >= limit:
            break
    return out


def _google_news(q, limit=20):
    url = ("https://news.google.com/rss/search?"
           + urllib.parse.urlencode({"q": q[:60], "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"}))
    root = ET.fromstring(http_get(url))
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        source = (item.findtext("source") or "").strip()
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        try:
            pub = parsedate_to_datetime(item.findtext("pubDate")).isoformat()
        except Exception:  # noqa: BLE001
            pub = ""
        out.append({"title": title, "link": (item.findtext("link") or "").strip(),
                    "source": source, "published": pub})
        if len(out) >= limit:
            break
    return out


INDICES = [("^TWII", "台股加權", "台灣"), ("^DJI", "道瓊工業", "美國"), ("^GSPC", "S&P 500", "美國"),
           ("^IXIC", "那斯達克", "美國"), ("^SOX", "費城半導體", "美國"), ("^N225", "日經 225", "日本"),
           ("^KS11", "韓國綜合", "韓國"), ("^HSI", "香港恆生", "香港"), ("000001.SS", "上證指數", "中國"),
           ("^GDAXI", "德國 DAX", "歐洲"), ("^FTSE", "英國富時 100", "歐洲"), ("TWD=X", "美元 / 台幣", "匯率")]


def global_indices():
    """全球主要指數與匯率（Yahoo Finance 非官方介面），平行抓取。"""
    from concurrent.futures import ThreadPoolExecutor

    def one(row):
        sym, name, region = row
        try:
            url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?"
                   + urllib.parse.urlencode({"range": "1d", "interval": "5m"}))
            res = json.loads(http_get(url, retries=1).decode("utf-8"))["chart"]["result"][0]
            m = res.get("meta") or {}
            closes = [c for c in (res["indicators"]["quote"][0].get("close") or []) if c is not None]
            price = m.get("regularMarketPrice") or (closes[-1] if closes else None)
            prev = m.get("chartPreviousClose") or m.get("previousClose")
            step = max(1, -(-len(closes) // 60))
            return {"symbol": sym, "name": name, "region": region, "price": price, "prev": prev,
                    "change": round(price - prev, 2) if price and prev else None,
                    "pct": round((price / prev - 1) * 100, 2) if price and prev else None,
                    "time": m.get("regularMarketTime"), "gmtoffset": m.get("gmtoffset"),
                    "spark": [round(c, 2) for i, c in enumerate(closes)
                              if i % step == 0 or i == len(closes) - 1]}
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        items = [r for r in ex.map(one, INDICES) if r]
    return {"fetched_at": datetime.now().isoformat(), "items": items}


def cmd_quote(args):
    q = realtime_quotes([c.upper() for c in args.codes])
    for c in args.codes:
        x = q.get(c.upper())
        if not x:
            print(f"{c}：查無即時報價")
            continue
        print(f"{c} {x['name']}  {fmt(x['price'])}  {'+' if (x['change'] or 0) > 0 else ''}"
              f"{fmt(x['change'])}  {x['time']}{'' if x['traded'] else '（買賣報價）'}")


# ---------------------------------------------------------------- 本機網站
def cmd_serve(args):
    """在本機開網站：http://127.0.0.1:<port>/
    只綁 127.0.0.1，區網其他電腦連不到。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    docs = BASE_DIR / "docs"
    page = docs / "index.html" if (docs / "index.html").exists() else BASE_DIR / "dashboard.html"
    if not page.exists():
        sys.exit("找不到看板頁面（docs/index.html 或 dashboard.html）")
    static_types = {".webmanifest": "application/manifest+json", ".js": "text/javascript",
                    ".png": "image/png", ".json": "application/json"}
    lock = threading.Lock()  # 一次只跑一個抓取
    allowed_hosts = {f"127.0.0.1:{args.port}", f"localhost:{args.port}"}

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):  # 安靜一點
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self):
            # 擋 DNS rebinding：Host 必須是本機
            return self.headers.get("Host", "") in allowed_hosts

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "host not allowed"})
            if urllib.parse.urlparse(self.path).path in ("/", "/index.html"):
                return self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            if self.path == "/api/data":
                return self._send(200, build_export())
            for route, fn in (("/api/fundamentals", lambda q: fundamentals_data((q.get("code") or [""])[0].upper())),
                              ("/api/txoi", lambda q: txoi_data()), ("/api/adr", lambda q: adr_data())):
                if self.path.startswith(route):
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    try:
                        return self._send(200, fn(qs))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    except Exception as e:  # noqa: BLE001
                        return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/futures"):
                try:
                    return self._send(200, futures_data())
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/define"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                q = (qs.get("q") or [""])[0]
                if not q.strip():
                    return self._send(400, {"error": "q 參數必填"})
                return self._send(200, define_term(q))
            if self.path.startswith("/api/revenue"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    return self._send(200, revenue_data((qs.get("code") or [""])[0].upper()))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/chips"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    return self._send(200, chips_data((qs.get("code") or [""])[0].upper()))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/news"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                q = (qs.get("q") or [""])[0].strip()
                if not q:
                    return self._send(400, {"error": "q 參數必填"})
                try:
                    return self._send(200, {"items": news_search(q)})
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/indices"):
                try:
                    return self._send(200, global_indices())
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/chart"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    return self._send(200, yahoo_chart((qs.get("code") or [""])[0].upper(),
                                                       (qs.get("range") or ["1d"])[0]))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            if self.path.startswith("/api/quote"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                codes = [c.strip().upper() for c in ",".join(qs.get("codes", [])).split(",")]
                try:
                    return self._send(200, {"fetched_at": datetime.now().isoformat(),
                                            "quotes": realtime_quotes(codes)})
                except Exception as e:  # noqa: BLE001
                    return self._send(502, {"error": str(e)})
            name = urllib.parse.urlparse(self.path).path.lstrip("/")  # 去掉 ?t= 等查詢字串
            f = docs / name
            if (re.fullmatch(r"[\w.-]+", name) and f.suffix in static_types
                    and f.is_file()):
                return self._send(200, f.read_bytes(), static_types[f.suffix])
            self._send(404, {"error": "not found"})

        def do_POST(self):
            # 擋 CSRF：只收本機 Host + JSON（別的網站送 JSON 會先被瀏覽器的 CORS 預檢擋下）
            if not self._host_ok():
                return self._send(403, {"error": "host not allowed"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "json only"})
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 10_000)
                req = json.loads(self.rfile.read(n) or b"{}")
            except Exception:  # noqa: BLE001
                return self._send(400, {"error": "bad json"})

            if self.path == "/api/watch":
                action = req.get("action")
                if action not in ("add", "remove"):
                    return self._send(400, {"error": "action 要是 add 或 remove"})
                wl, bad = change_watch(action, req.get("codes", []))
                return self._send(200, {"watchlist": wl, "invalid": bad})

            if self.path == "/api/update":
                codes = [c for c in req.get("codes", []) if CODE_RE.match(str(c))] or None
                if not lock.acquire(blocking=False):
                    return self._send(409, {"error": "已經在抓資料了，請稍候"})
                logs = []
                try:
                    run_update(only=codes, skip_news=bool(req.get("skip_news")),
                               log=lambda *a: logs.append(" ".join(map(str, a))))
                finally:
                    lock.release()
                print("\n".join(logs))
                return self._send(200, {"log": logs})
            self._send(404, {"error": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    print(f"看板已啟動：http://127.0.0.1:{args.port}/   （Ctrl+C 結束）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已關閉")


def main():
    ap = argparse.ArgumentParser(description="個人用台股資料蒐集工具")
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("update", help="抓資料存進 SQLite")
    u.add_argument("--skip-news", action="store_true")
    u.set_defaults(func=cmd_update)
    e = sub.add_parser("export", help="匯出看板用 JSON")
    e.add_argument("--out")
    e.set_defaults(func=cmd_export)
    r = sub.add_parser("report", help="印出單一公司摘要")
    r.add_argument("code")
    r.set_defaults(func=cmd_report)
    w = sub.add_parser("watch", help="管理自選清單")
    w.add_argument("action", choices=["add", "remove", "list"])
    w.add_argument("codes", nargs="*")
    w.add_argument("--fetch", action="store_true", help="新增後立刻抓資料並匯出 JSON")
    w.add_argument("--skip-news", action="store_true")
    w.set_defaults(func=cmd_watch)
    ho = sub.add_parser("holders", help="集保股權分散（大戶/散戶持股）→ docs/holders.json")
    ho.add_argument("--out", default="docs/holders.json")
    ho.set_defaults(func=cmd_holders)
    sn = sub.add_parser("snapshot", help="匯出全市場最新資料（給 App 新增任何代碼用）")
    sn.add_argument("--out", default="docs/market.json")
    sn.set_defaults(func=cmd_snapshot)
    q = sub.add_parser("quote", help="查即時股價")
    q.add_argument("codes", nargs="+")
    q.set_defaults(func=cmd_quote)
    s = sub.add_parser("serve", help="在本機開看板網站，可直接在網頁新增股票")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(func=cmd_serve)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
