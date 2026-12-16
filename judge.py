"""신호 판정과 아침 카드 만들기.

data/raw.csv를 읽어 지표마다 최신값·1주·1개월 변화·3개월 고점/저점을 계산하고,
판독 카드 4장의 임시값(로컬 파일, 저장소에는 없음)으로 층별 신호를 정한다.

만드는 파일
- data/dashboard.csv : 시트가 불러가는 표 (사람이 보는 화면)
- data/today.json    : Claude가 읽는 짧은 요약 (토큰 절약용)
- data/card.md       : 아침 카드 (휴대폰 알림용)
- data/state.json    : 어제 신호 (오늘 바뀐 것을 찾으려고)
- data/history.csv   : 날짜별 신호 기록

실행: python judge.py              (가장 최근 데이터 기준)
      python judge.py 2026-12-04   (그 날짜까지의 데이터로 판정, 시험용. 파일은 만들지 않고 화면에만 보여 줌)
"""

import csv
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


# ---------- 데이터 ----------
def load(asof=None):
    s = {}
    with (DATA / "raw.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if asof and r["date"] > asof:
                continue
            s.setdefault(r["id"], []).append((r["date"], float(r["value"])))
    for k in s:
        s[k].sort()
    return s


def last(ser):
    return ser[-1] if ser else (None, None)


def value_on_or_before(ser, day):
    v = None
    for d, x in ser:
        if d <= day:
            v = x
        else:
            break
    return v


def change(ser, days):
    """마지막 값과 days일 전(그 날이나 그 전의 가장 가까운 값)의 차이."""
    if not ser:
        return None
    d, x = ser[-1]
    past = value_on_or_before(ser, (date.fromisoformat(d) - timedelta(days=days)).isoformat())
    return None if past is None else x - past


def pct_change(ser, days):
    if not ser:
        return None
    d, x = ser[-1]
    past = value_on_or_before(ser, (date.fromisoformat(d) - timedelta(days=days)).isoformat())
    return None if not past else (x / past - 1) * 100


def window(ser, days):
    if not ser:
        return []
    start = (date.fromisoformat(ser[-1][0]) - timedelta(days=days)).isoformat()
    return [x for d, x in ser if d >= start]


def is_month_turn(d):
    """월말 2영업일·월초 2영업일 (대략: 말일 기준 3일 안, 1~3일)."""
    day = date.fromisoformat(d)
    nxt = (day.replace(day=28) + timedelta(days=4))
    month_end = nxt - timedelta(days=nxt.day)
    return (month_end - day).days <= 3 or day.day <= 3


# ---------- 판정 (임시값은 판독 카드 4장) ----------
def judge(s):
    sig, notes = {}, []

    # 배관: 준비금 기울기 (13주)
    r13 = change(s.get("WRBWFRBL", []), 91)
    if r13 is None:
        res_state = "자료 없음"
    elif r13 > 50:
        res_state = "증가"
    elif r13 < -50:
        res_state = "감소"
    else:
        res_state = "수평"
    sig["준비금 기울기"] = res_state

    # 배관: 가장 위험한 조합 5개 
    combo = {
        "TGA 급증(4주 +150B 이상)": (change(s.get("WTREGEN", []), 28) or 0) >= 150,
        "RRP 낮음(50B 미만)": (last(s.get("RRPONTSYD", []))[1] or 999) < 50,
        "준비금 감소(13주 −50B 이하)": res_state == "감소",
        "QT 지속(대차대조표 13주 −50B 이하)": (change(s.get("WALCL", []), 91) or 0) <= -50,
        "SOFR 상승 압력(최근 5일 평균 +3bp 이상)": (sum(window(s.get("SOFR_IORB", []), 7)) / max(len(window(s.get("SOFR_IORB", []), 7)), 1)) >= 3,
    }
    sig["배관 위험 조합"] = f"{sum(combo.values())}/5"
    sig["_배관 조합 상세"] = [k for k, v in combo.items() if v]

    # 조달: SOFR−IORB 
    sp = s.get("SOFR_IORB", [])
    run = 0
    run_all_turn = True
    for d, x in reversed(sp):
        if x > 5:
            run += 1
            run_all_turn = run_all_turn and is_month_turn(d)
        else:
            break
    if run >= 3 and not run_all_turn:
        fund = "방어"
    elif run >= 1:
        fund = "경계"
    else:
        fund = "정상"
    srf_last = last(s.get("SRF", []))[1] or 0
    srf_5d = max(window(s.get("SRF", []), 7) or [0])
    if fund == "정상" and srf_last >= 1:
        fund = "경계"
    sig["조달"] = fund
    if srf_5d >= 1:
        notes.append(f"SRF 최근 1주 최대 {srf_5d:.1f}B")

    # 금리
    w2, wr = change(s.get("DGS2", []), 7), change(s.get("DFII10", []), 7)
    m2, mr = change(s.get("DGS2", []), 30), change(s.get("DFII10", []), 30)
    hike = (change(s.get("IORB", []), 30) or 0) > 0
    if max(w2 or 0, wr or 0) >= 0.20:
        rate = "급등"
    elif max(m2 or 0, mr or 0) >= 0.15 or hike:
        rate = "압력"
    else:
        rate = "진정"
    sig["금리"] = rate
    if hike:
        notes.append("최근 1개월 안에 정책금리 인상")
    curve = last(s.get("T10Y2Y", []))[1]
    if curve is not None and curve < 0:
        notes.append("장단기 금리 역전")

    # 신용
    hy = s.get("HY", [])
    hy1m = change(hy, 30)
    hy_hi = bool(hy) and hy[-1][1] >= max(window(hy, 91))
    ccc1m = change(s.get("CCC", []), 30)
    if (hy1m or 0) >= 0.50 or hy_hi:
        credit = "확대"
    elif (hy1m or 0) >= 0.25:
        credit = "주의"
    else:
        credit = "안정"
    sig["신용"] = credit
    if hy_hi:
        notes.append("하이일드 3개월 최고")
    ig = s.get("IG", [])
    if ig and ig[-1][1] >= max(window(ig, 91)):
        notes.append("우량 회사채 3개월 최고")
    if hy1m and ccc1m and hy1m > 0 and ccc1m >= 0.5 and ccc1m >= 3 * hy1m:
        sig["취약기업 쏠림"] = "예"
    else:
        sig["취약기업 쏠림"] = "아니오"

    # 달러: 가장 위험한 조합 4개 
    spx = s.get("SPX", [])
    spx_dd = (spx[-1][1] / max(window(spx, 91)) - 1) * 100 if spx else 0
    dcombo = {
        "달러 급등(넓은 달러지수 4주 +2% 이상)": (pct_change(s.get("DTWEXBGS", []), 28) or 0) >= 2,
        "주식 급락(S&P500 3개월 고점 대비 −10% 이하)": spx_dd <= -10,
        "하이일드 확대(4주 +25bp 이상)": (change(hy, 28) or 0) >= 0.25,
        "신흥국 통화 약세(원/달러 4주 +3% 이상)": (pct_change(s.get("USDKRW", []), 28) or 0) >= 3,
    }
    sig["달러 위험 조합"] = f"{sum(dcombo.values())}/4"
    sig["_달러 조합 상세"] = [k for k, v in dcombo.items() if v]

    # 은행·실물: SLOOS 
    sl = s.get("SLOOS", [])
    q = 0
    for _, x in reversed(sl):
        if x > 0:
            q += 1
        else:
            break
    sig["SLOOS"] = "정상" if q == 0 else ("0선 위 1분기" if q == 1 else ("선별" if q == 2 else "구조적 차단"))
    nf = last(s.get("NFCI", []))[1]
    sig["NFCI"] = "자료 없음" if nf is None else ("긴축(0 위)" if nf > 0 else "완화(0 아래)")

    # 심리
    vix = last(s.get("VIX", []))[1] or 0
    sig["심리"] = "공포 극단" if vix >= 30 else ("경계" if vix >= 20 else "평온")

    # 위기 점검 3질문 (시트 양식 그대로)
    sig["질문1 금리 문제"] = {"급등": "예", "압력": "예(서서히)", "진정": "아니오"}[rate]
    sig["질문2 기업 신용 문제"] = {"확대": "예", "주의": "시작", "안정": "아니오"}[credit]
    sig["질문3 조달까지 번짐"] = {"방어": "예", "경계": "경계", "정상": "아니오"}[fund]
    sig["_메모"] = notes
    return sig


# ---------- 표 ----------
def fmt(x, unit):
    if x is None:
        return ""
    if unit in ("B$", "원", "pt"):
        return f"{x:,.1f}" if abs(x) < 1000 else f"{x:,.0f}"
    if unit == "bp":
        return f"{x:+.1f}"
    return f"{x:.2f}"


def chg_fmt(x, unit):
    if x is None:
        return ""
    if unit in ("%", "%p"):
        return f"{x * 100:+.0f}bp"
    if unit == "bp":
        return f"{x:+.1f}bp"
    return f"{x:+,.1f}"


def table(s, conf):
    rows = []
    for ind in conf["indicators"]:
        ser = s.get(ind["id"], [])
        if not ser:
            continue
        d, x = ser[-1]
        w3 = window(ser, 91)
        rows.append({
            "층": ind["layer"], "지표": ind["name"], "ID": ind["id"], "날짜": d,
            "값": fmt(x, ind["unit"]), "단위": ind["unit"],
            "1주": chg_fmt(change(ser, 7), ind["unit"]),
            "1개월": chg_fmt(change(ser, 30), ind["unit"]),
            "3개월 고점": fmt(max(w3), ind["unit"]), "3개월 저점": fmt(min(w3), ind["unit"]),
            "_raw": x, "_hi": x >= max(w3), "_lo": x <= min(w3),
        })
    return rows


DOT = {"급등": "●", "압력": "◐", "진정": "○", "확대": "●", "주의": "◐", "안정": "○",
       "방어": "●", "경계": "◐", "정상": "○"}


def card(sig, rows, changed, conf, asof):
    by = {r["ID"]: r for r in rows}

    def v(i):
        r = by.get(i)
        return f"{r['값']}{'' if r['단위'] in ('pt', '원') else r['단위'].replace('B$', 'B')}" if r else "-"

    lines = [f"# {asof} 지표 신호등 (자동)", ""]
    lines.append(f"번진 단계  금리 {DOT[sig['금리']]} {sig['금리']} · 신용 {DOT[sig['신용']]} {sig['신용']} · 조달 {DOT[sig['조달']]} {sig['조달']}")
    lines.append(f"배관 위험 조합 {sig['배관 위험 조합']} · 준비금 {sig['준비금 기울기']} · 달러 위험 조합 {sig['달러 위험 조합']} · 심리 {sig['심리']}")
    lines.append(f"SLOOS {sig['SLOOS']} · NFCI {sig['NFCI']}")
    lines.append("")
    if changed:
        lines.append("**오늘 바뀐 신호**")
        lines += [f"- {k}: {a} → {b}" for k, a, b in changed]
    else:
        lines.append("오늘 바뀐 신호: 없음")
    if sig["_메모"]:
        lines.append("")
        lines.append("메모: " + " · ".join(sig["_메모"]))
    lines.append("")
    lines.append(f"숫자: 준비금 {v('WRBWFRBL')} · TGA {v('WTREGEN')} · SOFR−IORB {v('SOFR_IORB')} · 2년 {v('DGS2')} · 10년 {v('DGS10')} · 실질 {v('DFII10')} · 하이일드 {v('HY')} · CCC {v('CCC')} · VIX {v('VIX')} · 넓은 달러 {v('DTWEXBGS')}")
    if sig["_배관 조합 상세"]:
        lines.append("배관 조합 해당: " + ", ".join(sig["_배관 조합 상세"]))
    if sig["_달러 조합 상세"]:
        lines.append("달러 조합 해당: " + ", ".join(sig["_달러 조합 상세"]))
    wd = date.fromisoformat(asof).weekday()
    if wd == 4:
        lines.append("")
        lines.append("이번 주 직접 확인: " + ", ".join(m["name"] for m in conf["manual"] if m["when"] != "분기"))
    lines.append("")
    lines.append("판정 기준: 판독 카드 4장의 임시값. 해석은 금요일 주간 판독에서.")
    return "\n".join(lines)


def wake_reasons(sig, hist):
    """Claude를 깨울 큰 변화만 고른다. 작은 변화는 카드에만 적는다.
    11~12월로 시험해 보니 '신호가 바뀐 날 모두'는 평일 31일 중 24일이라, 아래처럼 좁혔다(31일 중 8~9일)."""
    if not hist:
        return []
    p = hist[-1]
    n = lambda x: int(str(x).split("/")[0])
    why = []
    for k in ("조달", "SLOOS"):
        if p.get(k) and p[k] != sig[k]:
            why.append(f"{k} {p[k]} → {sig[k]}")
    for k in ("배관 위험 조합", "달러 위험 조합"):
        if p.get(k) and n(sig[k]) >= 3 > n(p[k]):
            why.append(f"{k} {sig[k]}")
    for k, top in (("금리", "급등"), ("신용", "확대"), ("심리", "공포 극단")):
        if sig[k] == top and all(h.get(k) != top for h in hist[-10:]):
            why.append(f"{k} {top} (2주 만에 처음)")
    return why


def main():
    asof_arg = sys.argv[1] if len(sys.argv) > 1 else None
    conf = json.loads((ROOT / "indicators.json").read_text(encoding="utf-8"))
    s = load(asof_arg)
    sig = judge(s)
    rows = table(s, conf)
    # 실제 실행 때는 한국 날짜를 붙인다 (FRED 값은 보통 하루 늦게 나온다. 지표별 날짜는 표에 있음)
    from datetime import datetime, timezone
    asof = asof_arg or datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    public = {k: v for k, v in sig.items() if not k.startswith("_")}

    state_file = DATA / "state.json"
    prev = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() and not asof_arg else {}
    prev_sig = prev.get("signals", {})
    changed = [(k, prev_sig[k], v) for k, v in public.items() if k in prev_sig and prev_sig[k] != v]

    hist_rows = []
    hist = DATA / "history.csv"
    if hist.exists():
        with hist.open(encoding="utf-8") as f:
            hist_rows = [r for r in csv.DictReader(f) if r["date"] < asof]
    why = wake_reasons(public, hist_rows)

    text = card(sig, rows, changed, conf, asof)
    if why:
        text = text.replace("\n\n", f"\n\n**확인 필요:** {' · '.join(why)}\n\n", 1)
    if asof_arg:  # 시험 모드: 화면에만
        print(text)
        return

    (DATA / "card.md").write_text(text + "\n", encoding="utf-8")
    with (DATA / "dashboard.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        # 시트가 날짜·"1/5"를 숫자로 바꾸지 않게 글자로 적는다
        wk = "월화수목금토일"
        sd = lambda d: f"{d} ({wk[date.fromisoformat(d).weekday()]})"
        sv = lambda v: (lambda a, b: f"{a}개 / {b}개")(*v.split("/")) if isinstance(v, str) and "/" in v else v
        w.writerow(["기준일", sd(asof), "", "", "", "", "", "", ""])
        for k, v in public.items():
            w.writerow(["신호", k, sv(v), "", "", "", "", "", ""])
        w.writerow([])
        cols = ["층", "지표", "날짜", "값", "단위", "1주", "1개월", "3개월 고점", "3개월 저점"]
        w.writerow(cols)
        for r in rows:
            w.writerow([sd(r[c]) if c == "날짜" else r[c] for c in cols])
    today = {
        "asof": asof,
        "signals": public,
        "changed": [{"신호": k, "어제": a, "오늘": b} for k, a, b in changed],
        "memo": sig["_메모"],
        "pipe_combo": sig["_배관 조합 상세"],
        "dollar_combo": sig["_달러 조합 상세"],
        "numbers": {r["ID"]: {"d": r["날짜"], "v": r["값"], "1w": r["1주"], "1m": r["1개월"],
                              **({"3m고점": True} if r["_hi"] else {}), **({"3m저점": True} if r["_lo"] else {})}
                    for r in rows},
        "wake_reasons": why,
        "wake_claude": bool(why) or date.fromisoformat(asof).weekday() == 4,
    }
    (DATA / "today.json").write_text(json.dumps(today, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    state_file.write_text(json.dumps({"asof": asof, "signals": public}, ensure_ascii=False, indent=1), encoding="utf-8")
    keys = list(public)
    kept = [r for r in hist_rows if r["date"] != asof]  # 같은 날 두 번 돌면 마지막 것만
    with hist.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date"] + keys)
        for r in kept:
            w.writerow([r["date"]] + [r.get(k, "") for k in keys])
        w.writerow([asof] + [public[k] for k in keys])
    print(text)


if __name__ == "__main__":
    main()
