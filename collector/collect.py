"""공개 공시(DART)에서 이익 전망 점검용 숫자만 모은다. 원문 텍스트는 저장하지 않는다.

회사마다 data/{코드}.json:
- contracts: 단일판매·공급계약 체결·해지 공시의 접수번호·날짜, 회사가 적은 '매출액 대비(%)', 계약금액(원), 계약 시작·종료일
- periodic: 사업보고서·반기보고서의 접수번호·날짜, 수주잔고(백만 원)와 그 합계 행 숫자·단위, 가동률 후보 값, 첫 제품 가격 행 숫자
이미 받은 접수번호는 건너뛴다. 제공처가 막으면(401/403/429, 한도) 그 묶음은 멈추고 받은 것까지 저장한다.
  python collector/collect.py --shard 0 --shards 4
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart  # noqa: E402
import parse  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SINCE = "20190101"
VERSION = 1


def window(text, pat, size, near=None, span=3000):
    ms = list(re.finditer(pat, text))
    if not ms:
        return None
    if near:
        for m in ms:
            if re.search(near, text[m.start(): m.start() + span]):
                return text[m.start(): m.start() + size]
    return text[ms[0].start(): ms[0].start() + size]


def periodic_facts(body):
    o = window(body, r"수주\s*(상황|현황|잔고)", 9000, near=r"잔\s*고")
    c = window(body, r"생산\s*능력|가동\s*률", 9000, near=r"가동\s*률")
    p = window(body, r"가격\s*변동\s*(추이|현황)|가격\s*추이", 5000, near=r"단위|\|", span=1500) or window(body, r"가격\s*변동", 5000)
    f = {"has_order_table": bool(o and re.search(r"잔\s*고", o)), "backlog_mkrw": parse.parse_backlog(o),
         "util": parse.parse_util(c), "price_change": parse.parse_price(p)}
    if o:  # 다시 읽을 수 있게 숫자만 따로 남긴다
        m = re.search(r"수\s*주\s*잔\s*고|잔\s*고", o)
        if m:
            f["backlog_unit"] = parse.unit_before(o, m.start())
            cs = parse.cells(o[m.start():m.start() + 6000])
            tot = [i for i, x in enumerate(cs) if re.fullmatch(r"(총\s*)?합\s*계|총\s*계|계", x)]
            f["backlog_total_row"] = parse.row_numbers(cs, tot[0]) if tot else None
    if c:
        cs = parse.cells(c[:9000])
        for i, x in enumerate(cs):
            if re.search(r"가\s*동\s*률", x):
                f["util_candidates"] = [parse.num(y.rstrip("% ")) for y in cs[i + 1:i + 60] if re.fullmatch(parse.NUM + r"\s*%?", y)][:12]
                break
    return f


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"contracts": [], "periodic": []}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    a = ap.parse_args()
    tickers = [t.strip() for t in (ROOT / "tickers.txt").read_text().split() if t.strip()][a.shard::a.shards]
    codes = dart.corp_codes()
    fails = 0
    for t in tickers:
        corp = codes.get(t)
        if not corp:
            continue
        path = DATA / f"{t}.json"
        d = load(path)
        seen = {x["rcept_no"] for x in d["contracts"]} | {x["rcept_no"] for x in d["periodic"]}
        try:
            for dt, no, nm in dart.listing(corp, "I", SINCE):
                if no in seen or "공급계약" not in nm:
                    continue
                try:
                    x = dart.document(no)
                    fails = 0
                except RuntimeError:
                    fails += 1
                    if fails >= 15:
                        raise
                    time.sleep(30 if fails >= 5 else 2)
                    continue
                r = parse.parse_contract({"rcept_no": no, "rcept_dt": dt, "report_nm": nm, "text": dart.to_text(x)[:6000] if x else ""})
                r["report"] = "해지" if r.pop("cancel") else "체결"
                d["contracts"].append(r)
            for dt, no, nm in dart.listing(corp, "A", SINCE):
                if no in seen or not ("사업보고서" in nm or "반기보고서" in nm):
                    continue
                try:
                    x = dart.document(no)
                    fails = 0
                except RuntimeError:
                    fails += 1
                    if fails >= 15:
                        raise
                    time.sleep(30 if fails >= 5 else 2)
                    continue
                f = periodic_facts(dart.business_section(x)) if x else {}
                d["periodic"].append({"rcept_no": no, "rcept_dt": dt, "kind": "annual" if "사업보고서" in nm else "half",
                                      "correction": nm.startswith("[") and "정정" in nm, **f})
        except dart.Blocked as e:
            print("blocked:", e, flush=True)
            break
        except RuntimeError as e:
            print("stopped:", e, flush=True)
            break
        finally:
            d["contracts"].sort(key=lambda r: r["rcept_no"])
            d["periodic"].sort(key=lambda r: r["rcept_no"])
            d["version"] = VERSION
            DATA.mkdir(exist_ok=True)
            path.write_text(json.dumps(d, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
        print(t, len(d["contracts"]), len(d["periodic"]), flush=True)


if __name__ == "__main__":
    main()
