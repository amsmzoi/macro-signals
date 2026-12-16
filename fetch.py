"""거시지표 받기.

indicators.json에 적힌 지표를 FRED(무료 CSV)·야후·뉴욕연은에서 받아
data/raw.csv (날짜, ID, 값) 한 파일에 쌓는다.

- 키가 필요 없는 공개 주소만 쓴다. 파이썬 기본 기능만 쓴다(추가 설치 없음).
- 받지 못한 지표는 이전에 받아 둔 값을 그대로 둔다. 실패는 data/fetch_log.txt에 남긴다.

실행: python fetch.py
"""

import csv
import json
import os
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RAW = DATA / "raw.csv"
LOG = DATA / "fetch_log.txt"
KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
START = (date.today() - timedelta(days=420)).isoformat()

log_lines = []


def log(msg):
    line = f"[{datetime.now(KST):%Y-%m-%d %H:%M}] {msg}"
    log_lines.append(line)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode(), flush=True)


def get(url, tries=2, timeout=25):
    # FRED는 브라우저처럼 꾸민 요청을 느리게 처리해서, FRED에만 단순한 이름을 쓴다
    ua = "macro-signals/1.0" if "stlouisfed.org" in url else UA
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # 네트워크가 잠깐 끊길 때 대비
            last = e
            time.sleep(2 * (i + 1))
    raise last


FRED_KEY = os.environ.get("FRED_API_KEY", "").strip()
fred_fail_streak = 0


def fred(series, scale):
    """FRED_API_KEY가 있으면 공식 API, 없으면 키 없는 CSV 주소로 받는다.
    연속 2번 실패하면 나머지 FRED 지표는 건너뛴다(막힌 곳에서 오래 기다리지 않으려고)."""
    global fred_fail_streak
    if fred_fail_streak >= 2:
        raise RuntimeError("FRED 접속이 막혀 건너뜀")
    t0 = time.time()
    try:
        out = {}
        if FRED_KEY:
            d = json.loads(get("https://api.stlouisfed.org/fred/series/observations"
                               f"?series_id={series}&api_key={FRED_KEY}&file_type=json&observation_start={START}"))
            for o in d["observations"]:
                if o["value"] not in (".", ""):
                    out[o["date"]] = round(float(o["value"]) * scale, 6)
        else:
            text = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={START}")
            for d, v in list(csv.reader(text.splitlines()))[1:]:
                if v not in (".", ""):
                    out[d] = round(float(v) * scale, 6)
        fred_fail_streak = 0
        log(f"FRED {series} {len(out)}개 {time.time() - t0:.1f}초 ({'API 키' if FRED_KEY else 'CSV'})")
        return out
    except Exception:
        fred_fail_streak += 1
        raise


def yahoo(ticker):
    t = urllib.request.quote(ticker)
    d = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{t}?range=1y&interval=1d"))
    res = d["chart"]["result"][0]
    meta = res["meta"]
    off = meta.get("gmtoffset", 0)
    end = meta.get("currentTradingPeriod", {}).get("regular", {}).get("end", 0)
    now = time.time()
    out = {}
    closes = res["indicators"]["quote"][0]["close"]
    for ts, c in zip(res["timestamp"], closes):
        if c is None:
            continue
        # 장이 아직 끝나지 않은 오늘 값은 버린다
        if ts >= end - 86400 and now < end and ts > now - 86400:
            continue
        out[datetime.fromtimestamp(ts + off, timezone.utc).date().isoformat()] = round(c, 4)
    return out


def nyfed_sofr_pct():
    d = json.loads(get("https://markets.newyorkfed.org/api/rates/secured/sofr/last/300.json"))
    return {r["effectiveDate"]: round((r["percentPercentile75"] - r["percentPercentile25"]) * 100, 2)
            for r in d["refRates"] if r.get("percentPercentile75") is not None}


def nyfed_srf():
    out = {}
    start = date.fromisoformat(START)
    while start < date.today():
        end = min(start + timedelta(days=90), date.today())
        d = json.loads(get("https://markets.newyorkfed.org/api/rp/results/search.json"
                           f"?operationTypes=Repo&startDate={start}&endDate={end}"))
        for o in d.get("repo", {}).get("operations", []):
            day = o["operationDate"]
            out[day] = out.get(day, 0) + o.get("totalAmtAccepted", 0) / 1e9
        start = end + timedelta(days=1)
    return {k: round(v, 3) for k, v in out.items()}


def load_raw():
    data = {}
    if RAW.exists():
        with RAW.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                data.setdefault(r["id"], {})[r["date"]] = float(r["value"])
    return data


def main():
    DATA.mkdir(exist_ok=True)
    conf = json.loads((ROOT / "indicators.json").read_text(encoding="utf-8"))
    data = load_raw()
    ok, fail = 0, []
    for ind in conf["indicators"]:
        src = ind["source"]
        try:
            if src == "fred":
                got = fred(ind["src"], ind.get("scale", 1))
            elif src == "yahoo":
                got = yahoo(ind["src"])
            elif src == "nyfed" and ind["src"] == "sofr_pct":
                got = nyfed_sofr_pct()
            elif src == "nyfed" and ind["src"] == "srf":
                got = nyfed_srf()
            else:
                continue
            if not got:
                raise ValueError("빈 데이터")
            data.setdefault(ind["id"], {}).update(got)
            ok += 1
        except Exception as e:
            fail.append(ind["id"])
            log(f"실패 {ind['id']}: {e}")
        time.sleep(0.3)

    # 계산 지표: SOFR−IORB (bp)
    s, i = data.get("SOFR", {}), data.get("IORB", {})
    data["SOFR_IORB"] = {d: round((s[d] - i[d]) * 100, 1) for d in s if d in i}

    with RAW.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "id", "value"])
        for k in sorted(data):
            for d in sorted(data[k]):
                w.writerow([d, k, data[k][d]])
    log(f"받기 끝: 성공 {ok}, 실패 {len(fail)} {fail}")
    LOG.write_text("\n".join(log_lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
