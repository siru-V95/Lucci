"""얍카 마트거래현황에서 시세를 받아 snapshot.js의 시세(prices)와 기준 시각을 새로 씁니다.

얍카 시세는 하루에 한 번(오전 6시 점검 이후) 바뀌므로 GitHub Actions가 매일 한 번 실행합니다.
아이템 레시피·이름·아이콘은 그대로 두고 시세만 바꿉니다.
"""
import datetime, http.cookiejar, json, re, sys, time, urllib.parse, urllib.request

BASE = "https://www.yapcar.co.kr"
PAGE = BASE + "/page/Guide/info_marketvalue.php"
AJAX = BASE + "/page/Guide/ajax/info_marketvalue.ajax.php"
UA = "Mozilla/5.0 (compatible; yapcar-craft-calc)"
CHECK_PEB = 10_000_000  # 수표 1장 = 1,000만 펩
DAY = 7


class Market:
    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.refresh()

    def refresh(self):
        # 얍카가 가끔 클라우드 서버의 접속을 막아서(403), 몇 번 기다렸다 다시 시도합니다.
        for attempt in range(6):
            try:
                html = self.op.open(urllib.request.Request(PAGE, headers={"User-Agent": UA}), timeout=30).read().decode()
                break
            except urllib.error.HTTPError as e:
                if e.code not in (403, 429, 503) or attempt == 5:
                    raise
                print("얍카가 접속을 거절해서 기다립니다", e.code, flush=True)
                time.sleep(30 * (attempt + 1))
        m = re.search(r'g5_ajax_token = "([^"]+)"', html)
        if not m:
            raise RuntimeError("얍카 페이지에서 토큰을 찾지 못했습니다")
        self.token = m.group(1)

    def post(self, **data):
        for attempt in range(5):
            req = urllib.request.Request(AJAX, data=urllib.parse.urlencode(data).encode(), headers={
                "User-Agent": UA, "X-Ajax-Token": self.token, "X-Requested-With": "XMLHttpRequest", "Referer": PAGE})
            try:
                return json.loads(self.op.open(req, timeout=60).read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    time.sleep(3); self.refresh()
                elif e.code in (429, 503):
                    time.sleep(5 * (attempt + 1))
                else:
                    raise
        raise RuntimeError("얍카가 계속 요청을 거절합니다")


def price(m, item_id):
    d = m.post(proc="search", item="", archive_item=item_id, day=DAY, word_option=1, page=1, per_page=50, sort_column="", sort_order="")
    if not d or d.get("msgcode") is not None:
        return {"status": "maintenance" if d and str(d.get("msgcode")) == "-2" else "none"}
    rows = []
    for r in d.get("items") or []:
        count = float(r.get("count") or 0)
        peb = float(r["price_peb"]) if r.get("price_peb") is not None else float(r["price"]) * (CHECK_PEB if str(r.get("currency")) == "1" else 1)
        if count:
            rows.append((r.get("datetime"), peb / count))
    if not rows:
        return {"status": "none"}
    units = sorted(u for _, u in rows)
    first = d["items"][0]
    total = sum(float(r.get("price_peb") or 0) for r in d["items"])
    avg = float(first["average_price_peb"]) if first.get("average_price_peb") is not None else sum(units) / len(units)
    return {"status": "ok", "avg": round(avg), "min": round(units[0]), "median": round(units[len(units) // 2]),
            "last": round(rows[0][1]), "lastDate": rows[0][0], "trades": int(d.get("total_count") or len(rows))}


def main(path="snapshot.js"):
    src = open(path, encoding="utf-8").read()
    snap = json.loads(src.split("=", 1)[1].rstrip().rstrip(";"))
    ids = sorted(int(k) for k in snap["prices"])
    from concurrent.futures import ThreadPoolExecutor
    today = (datetime.datetime.utcnow() + datetime.timedelta(hours=9 - 6)).strftime("%Y-%m-%d")
    if "--force" not in sys.argv and snap.get("generated", "") >= today + " 06:00":
        print("오늘 시세는 이미 받았습니다", snap["generated"]); return
    m = Market()
    markets = [m, m, m]  # 한 세션을 같이 쓰고, 얍카에 무리가 가지 않게 동시에 3개까지만
    out, ok, failed = {}, 0, 0

    def one(job):
        i, x = job
        try:
            p = price(markets[i % 3], x)
        except Exception:  # 한 아이템 실패는 어제 시세를 그대로 둡니다
            return x, None
        time.sleep(0.2)
        return x, p

    with ThreadPoolExecutor(3) as pool:
        for n, (x, p) in enumerate(pool.map(one, enumerate(ids))):
            if p is None:
                failed += 1
                p = snap["prices"][str(x)]
                if failed >= 30 and failed > n * 0.8:
                    sys.exit("얍카가 요청을 거의 다 거절해서 멈춥니다 (%d/%d)" % (failed, n + 1))
            if p["status"] == "maintenance":
                sys.exit("얍카 시세 갱신 시간이라 다음에 다시 시도합니다")
            out[str(x)] = p
            ok += p["status"] == "ok"
            if n % 100 == 0:
                print(n, len(ids), flush=True)
    if failed > len(ids) // 2:
        sys.exit("절반 넘게 실패해서 저장하지 않습니다 (%d/%d)" % (failed, len(ids)))
    snap["prices"] = out
    snap["generated"] = (datetime.datetime.utcnow() + datetime.timedelta(hours=9)).strftime("%Y-%m-%d %H:%M")
    snap["day"] = DAY
    js = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    open(path, "w", encoding="utf-8").write("window.YAPCAR_SNAPSHOT=" + js + ";\n")
    print("done", len(ids), "ok", ok, "failed", failed, snap["generated"])


if __name__ == "__main__":
    main(*[a for a in sys.argv[1:] if not a.startswith("--")])
