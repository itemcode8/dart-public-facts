"""과거 지배구조 숫자 (OpenDART). 회사 단위 숫자만 저장한다. 사람 이름·생년·개인별 보수는 저장도 출력도 하지 않는다.

governance/{코드}.json:
- years[사업연도]: stake_pct(최대주주+특수관계인 의결권 있는 주식 지분 합계 %), stake_src(total=계 행 / sum=더한 값),
  holder_listed(최대주주가 상장회사일 때만 그 종목 코드), pay_n·pay_won(이사·감사 인원수와 보수총액; 1명이면 빼고 pay_hidden=true),
  audit(당기·전기·전전기별 감사의견 종류, 2020·2022·2024년 보고서)
- capital: 본인 회사의 주요사항보고서(유상증자·전환사채·신주인수권부사채·교환사채 결정)의 날짜·접수번호·종류·정정 여부
이미 받은 해는 건너뛴다. 제공처가 막으면 그 묶음은 멈추고 받은 것까지 저장한다.
  python collector/governance.py --shard 0 --shards 4
"""
import argparse
import io
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "governance"
PAY = range(2018, 2025)
FULL = range(2020, 2025)
AUDIT = (2020, 2022, 2024)  # 한 보고서에 3년치 의견이 있어 해마다 묻지 않는다
KINDS = ("유상증자결정", "전환사채권발행결정", "신주인수권부사채권발행결정", "교환사채권발행결정")


def num(x):
    x = str(x or "").replace(",", "").replace("%", "").strip()
    try:
        return float(x)
    except ValueError:
        return None


def corps():
    with zipfile.ZipFile(io.BytesIO(dart.request("corpCode.xml"))) as z:
        root = ET.fromstring(z.read("CORPCODE.xml"))
    code, names = {}, {}
    for e in root.findall("list"):
        t = (e.findtext("stock_code") or "").strip()
        if t:
            code[t] = e.findtext("corp_code")
            names[norm(e.findtext("corp_name"))] = t
    return code, names


def norm(s):
    s = re.sub(r"주식회사|\(주\)|㈜|（주）|\(유\)|유한회사", "", s or "")
    return re.sub(r"[\s·.,]", "", s).upper()


def voting(k):
    k = re.sub(r"\s", "", k or "")
    if "우선" in k or "의결권없" in k or "종류" in k:
        return False
    return "보통" in k or "의결권있" in k or "의결권이있" in k or k in ("", "-")


def stake(rows, names):
    """보통주 지분 합계와, 최대주주가 상장회사면 종목 코드. 이름은 여기서만 쓰고 버린다."""
    tot, parts, holder = None, [], None
    for r in rows:
        nm, rel = re.sub(r"\s", "", r.get("nm") or ""), re.sub(r"\s", "", r.get("relate") or "")
        p = num(r.get("trmend_posesn_stock_qota_rt"))
        if not voting(r.get("stock_knd")) or p is None:
            continue
        if nm in ("계", "합계", "소계", "총계"):
            tot = max(tot or 0, p)
            continue
        parts.append((p, nm, rel))
    if parts:
        own = [x for x in parts if x[2] in ("본인", "최대주주", "최대주주본인")] or [max(parts)]
        holder = names.get(norm(own[0][1]))
    if tot is not None:
        return round(tot, 2), "total", holder
    return (round(sum(x[0] for x in parts), 2), "sum", holder) if parts else (None, None, None)


def pay(rows):
    r = next((x for x in rows if num(x.get("mendng_totamt")) is not None), None)
    if not r:
        return {}
    n, w = num(r.get("nmpr")), num(r.get("mendng_totamt"))
    if n is None or n < 2:
        return {"pay_hidden": True}
    return {"pay_n": int(n), "pay_won": int(w)}


def audit(rows):
    """당기·전기·전전기별 감사의견 종류 (별도·연결이 따로 있으면 여러 개)."""
    out = {}
    for r in rows:
        a, y = (re.sub(r"\s", "", r.get(k) or "") for k in ("adt_opinion", "bsns_year"))
        k = "전전기" if "전전기" in y else "전기" if "전기" in y else "당기" if "당기" in y else y or "?"
        out.setdefault(k, []).append("부적정" if "부적정" in a else "거절" if "거절" in a else "한정" if "한정" in a else "적정" if "적정" in a else "없음")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0, help="묶음마다 앞의 몇 곳만 (0이면 모두)")
    a = ap.parse_args()
    ts = (Path(__file__).resolve().parent / "governance_tickers.txt").read_text().split()[a.shard::a.shards]
    ts = ts[:a.limit] if a.limit else ts
    code, names = corps()
    OUT.mkdir(exist_ok=True)
    fails = 0
    for t in ts:
        c, f = code.get(t), OUT / f"{t}.json"
        if not c:
            print(t, "no corp code", flush=True)
            continue
        d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"years": {}, "capital": None}
        try:
            for y in PAY:
                v = d["years"].setdefault(str(y), {})
                q = {"corp_code": c, "bsns_year": str(y), "reprt_code": "11011"}
                try:
                    if "p" not in v.get("done", ""):
                        v.update(pay(dart.api("hmvAuditAllSttus.json", **q).get("list") or []))
                        v["done"] = v.get("done", "") + "p"
                    if y in FULL and "s" not in v["done"]:
                        s, src, h = stake(dart.api("hyslrSttus.json", **q).get("list") or [], names)
                        v.update({"stake_pct": s, "stake_src": src, "holder_listed": h if h != t else None})
                        v["done"] += "s"
                    if y in AUDIT and ("a" not in v["done"] or isinstance(v.get("audit"), list)):
                        v["audit"] = audit(dart.api("accnutAdtorNmNdAdtOpinion.json", **q).get("list") or [])
                        v["done"] = v["done"].replace("a", "") + "a"
                    fails = 0
                except dart.Blocked:
                    raise
                except RuntimeError as e:
                    fails += 1
                    print(t, y, e, flush=True)
                    if fails >= 10:
                        raise
            if d["capital"] is None:
                ev = []
                for dt, no, nm in dart.listing(c, "B", "20181201"):
                    n = nm.replace(" ", "")
                    k = next((k for k in KINDS if k in n), None)
                    if k and "종속회사" not in n and "자회사" not in n:
                        ev.append({"rcept_dt": dt, "rcept_no": no, "kind": k, "correction": "정정]" in n, "withdrawn": "철회" in n})
                d["capital"] = sorted(ev, key=lambda x: x["rcept_no"])
        except RuntimeError as e:
            print("stopped:", e, flush=True)
            break
        finally:
            f.write_text(json.dumps(d, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
        print(t, "ok", flush=True)


if __name__ == "__main__":
    main()
