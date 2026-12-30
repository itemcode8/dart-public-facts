"""확인용 회사 목록(holdout/companies.json)의 과거 공시 숫자와 월말 주가를 받는다 (GitHub Actions에서 수동 실행).

  python3 collector/history.py filings --raw DIR --shard N --shards M
    사업보고서 2016~작년, 분기·반기 보고서 2020~올해(전체 재무제표, 연결 없으면 별도), 연말 주식 수(2019~),
    주요사항·거래소 공시 목록(2015~), 임원·5% 주주 현황을 DIR/{코드}/ 에 원본 응답 그대로 저장한다.
    이미 받은 파일은 건너뛴다. 결과는 커밋하지 않고 실행 산출물로만 남긴다.
  python3 collector/history.py prices --out DIR
    월말 종가(분할·배당 조정 포함)를 공개 차트(야후 파이낸스, 실패하면 네이버)에서 받아 DIR/{코드}.json 에 저장한다.
OpenDART 키는 저장소 비밀값으로만 쓴다. 401/403/429나 한도 상태가 오면 그날 수집을 멈춘다.
"""
import argparse
import json
import sys
import time
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dart  # noqa: E402

LIST = HERE.parent / "holdout" / "companies.json"


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def disclosures(corp, kind):
    out, page = [], 1
    while page <= 60:
        obj = dart.api("list.json", corp_code=corp, bgn_de="20150101", end_de=date.today().strftime("%Y%m%d"), pblntf_ty=kind,
                       page_no=str(page), page_count="100")
        if obj["status"] != "000":
            break
        out += [{k: r.get(k) for k in ("rcept_no", "rcept_dt", "report_nm", "flr_nm", "rm")} | {"type": kind} for r in obj.get("list") or []]
        if page >= int(obj.get("total_page") or 1):
            break
        page += 1
    return out


def filings(raw, shard, shards):
    comps = json.loads(LIST.read_text(encoding="utf-8"))["companies"][shard::shards]
    today = date.today()
    jobs = [(y, "11011") for y in range(2016, today.year)] + [(y, p) for y in range(2020, today.year + 1) for p in ("11013", "11012", "11014")]
    for c in comps:
        t, corp = c["ticker"], c.get("corp_code")
        dest = raw / t
        n = {"cfs": 0, "ofs": 0, "none": 0}
        try:
            for y, p in jobs:
                f = dest / f"financial_{y}_{p}.json"
                if f.exists():
                    continue
                obj = fs = None
                for fs in ("CFS", "OFS"):
                    obj = dart.api("fnlttSinglAcntAll.json", corp_code=corp, bsns_year=str(y), reprt_code=p, fs_div=fs)
                    if obj["status"] == "000" and obj.get("list"):
                        break
                if obj["status"] == "000" and obj.get("list"):
                    n["cfs" if fs == "CFS" else "ofs"] += 1
                    save(f, {"fs_div": fs, "response": obj})
                else:
                    n["none"] += 1
                if p == "11011" and y >= 2019:
                    save(dest / f"shares_{y}_{p}.json", {"response": dart.api("stockTotqySttus.json", corp_code=corp, bsns_year=str(y), reprt_code=p)})
            if not (dest / "disclosures.json").exists():
                save(dest / "disclosures.json", {"list": disclosures(corp, "B") + disclosures(corp, "I")})
                for ep in ("elestock.json", "majorstock.json"):
                    save(dest / ep, {"response": dart.api(ep, corp_code=corp)})
        except dart.Blocked as e:
            print("blocked, stopping:", e, flush=True)
            return
        except Exception as e:  # noqa: BLE001 - 한 회사가 실패해도 다음 회사로
            print("fail", t, str(e)[:120], flush=True)
            continue
        print(t, c["name"], n, flush=True)


UA = {"User-Agent": "Mozilla/5.0 (personal research script)"}


def get(url):
    err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(2 + 3 * attempt)
    raise RuntimeError(f"{url.split('?')[0]}: {err}")


def yahoo(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}?range=10y&interval=1mo&events=div%7Csplit"
    res = json.loads(get(url))["chart"]["result"][0]
    ts = res.get("timestamp") or []
    q = res["indicators"]["quote"][0]
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or [None] * len(ts)
    off = (res.get("meta") or {}).get("gmtoffset") or 0
    n = len(ts)
    by = {}
    for t, c, a, v, h in zip(ts, q["close"], adj, q.get("volume") or [None] * n, q.get("high") or [None] * n):
        if c is None:
            continue
        m = datetime.fromtimestamp(t + off, timezone.utc).strftime("%Y-%m")
        by[m] = {"month": m, "close": c, "adjclose": a, "high": h, "volume": v}
    splits = [{"date": datetime.fromtimestamp(v["date"], timezone.utc).strftime("%Y-%m-%d"), "numerator": v["numerator"], "denominator": v["denominator"]}
              for v in ((res.get("events") or {}).get("splits") or {}).values()]
    return [by[m] for m in sorted(by)], splits


def naver(code):
    txt = get(f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=month&count=130&requestType=0").decode("euc-kr", "replace")
    rows = []
    for part in txt.split('data="')[1:]:
        f = part.split('"')[0].split("|")
        rows.append({"month": f"{f[0][:4]}-{f[0][4:6]}", "close": float(f[4]), "adjclose": None})
    return rows


def prices(out):
    out.mkdir(parents=True, exist_ok=True)
    for c in json.loads(LIST.read_text(encoding="utf-8"))["companies"]:
        code, market = c["ticker"], c.get("market")
        d = None
        for s in ([f"{code}.KQ", f"{code}.KS"] if market == "KOSDAQ" else [f"{code}.KS", f"{code}.KQ"]):
            try:
                rows, splits = yahoo(s)
                if rows:
                    d = {"symbol": s, "month_basis": "exchange_local", "source": "yahoo chart (monthly; close·high = 분할 조정, adjclose = 배당·분할 조정, volume = 월 거래량 주식 수)",
                         "rows": rows, "splits": sorted(splits, key=lambda x: x["date"])}
                    break
            except Exception as e:  # noqa: BLE001
                print("yahoo fail", s, str(e)[:80], flush=True)
        if d is None:
            try:
                d = {"symbol": code, "source": "naver chart (monthly close, 배당 미반영)", "rows": naver(code), "splits": None}
            except Exception as e:  # noqa: BLE001
                print("FAIL", code, str(e)[:80], flush=True)
                continue
        d["collected_at_utc"] = datetime.now(timezone.utc).isoformat()
        (out / f"{code}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        print(code, d["symbol"], len(d["rows"]), d["rows"][0]["month"] if d["rows"] else "-", flush=True)
        time.sleep(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["filings", "prices"])
    ap.add_argument("--raw")
    ap.add_argument("--out")
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    a = ap.parse_args()
    if a.mode == "filings":
        filings(Path(a.raw), a.shard, a.shards)
    else:
        prices(Path(a.out))
