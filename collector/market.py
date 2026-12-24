"""전 상장사 재무 숫자 (OpenDART). 숫자와 접수번호만 저장한다.

multi: 코스피·코스닥·코넥스 전 회사의 주요 계정(다중회사 주요계정, 100곳씩) → market/multi/{연도}_{보고서}.json
full : 최근 분기 보고서가 있는 회사의 2025 사업보고서 전체 재무제표에서 정한 계정만 (당기·전기·전전기) → market/full/{샤드}.jsonl
다시 실행하면 이미 받은 것은 건너뛴다.
"""
import argparse
import json
import re
import xml.etree.ElementTree as ET
import io
import zipfile
from pathlib import Path

import dart

ROOT = Path(__file__).resolve().parents[1] / "market"
REPORTS = [(2025, "11011"), (2026, "11014"), (2026, "11012"), (2026, "11013"), (2025, "11014"), (2025, "11012"), (2025, "11013"),
           (2024, "11014"), (2024, "11012"), (2024, "11013"), (2022, "11011"), (2023, "11011"), (2024, "11011")]
ACC = {"매출액": "rev", "수익(매출액)": "rev", "영업수익": "rev", "영업이익": "op", "당기순이익": "ni", "자본총계": "eq", "부채총계": "li",
       "자산총계": "as", "유동자산": "ca", "유동부채": "cl"}
COLS = ("thstrm_amount", "thstrm_add_amount", "frmtrm_amount", "frmtrm_add_amount", "bfefrmtrm_amount")
KEEP = re.compile(r"(Revenue|GrossProfit|OperatingIncomeLoss|ProfitLossFromOperatingActivities|ProfitLossBeforeTax|IncomeTaxExpense|ProfitLossAttributableToOwnersOfParent"
                  r"|_ProfitLoss$|BasicEarningsLossPerShare$|_Equity$|EquityAttributableToOwnersOfParent|_Assets$|_Liabilities$|CurrentAssets$|CurrentLiabilities$"
                  r"|CashAndCashEquivalents$|ShorttermDepositsNot|ShortTermDepositsNot|TradeAndOtherCurrentReceivables|CurrentTradeReceivables|ShortTermTradeReceivable"
                  r"|_Inventories$|CashFlowsFromUsedInOperatingActivities$|PurchaseOfPropertyPlantAndEquipment|PurchaseOfIntangibleAssets"
                  r"|AdjustmentsForAssetsLiabilities|DividendsPaid|AcquisitionOfTreasuryShares|PaymentsToAcquireOrRedeem|InterestPaid|DepreciationAndAmortisationExpense"
                  r"|Borrowings|BondsIssued|Bond$|ConvertibleBonds|ExchangeableBond|BankLoans|LoansReceived|LeaseLiabilities|CommercialPapers|FinanceCosts|InterestExpense)", re.I)


def num(x):
    try:
        return int(float(str(x).replace(",", "")))
    except (TypeError, ValueError):
        return None


def listed():
    with zipfile.ZipFile(io.BytesIO(dart.request("corpCode.xml"))) as z:
        root = ET.fromstring(z.read("CORPCODE.xml"))
    return [(e.findtext("stock_code").strip(), e.findtext("corp_code"), e.findtext("corp_name"))
            for e in root.findall("list") if e.findtext("stock_code", "").strip()]


def run_multi(shard, shards):
    out = ROOT / "multi"
    out.mkdir(parents=True, exist_ok=True)
    cf = ROOT / "companies.json"
    if not cf.exists():
        cf.write_text(json.dumps(listed(), ensure_ascii=False, indent=0), encoding="utf-8")
    cos = json.loads(cf.read_text(encoding="utf-8"))
    for y, rp in REPORTS[shard::shards]:
        f = out / f"{y}_{rp}.json"
        if f.exists():
            continue
        res, miss = {}, 0
        for i in range(0, len(cos), 100):
            chunk = cos[i:i + 100]
            code = {c: t for t, c, _ in chunk}
            try:
                obj = dart.api("fnlttMultiAcnt.json", corp_code=",".join(code), bsns_year=str(y), reprt_code=rp)
            except dart.Blocked:
                raise
            except RuntimeError as e:
                print("fail", y, rp, i, e, flush=True)
                miss += 1
                continue
            for r in obj.get("list") or []:
                k = ACC.get((r.get("account_nm") or "").replace(" ", "")) or ACC.get((r.get("account_nm") or "").replace(" ", "").split("(")[0])
                t = code.get(r.get("corp_code"))
                if not k or not t:
                    continue
                d = res.setdefault(t, {"rcept": r.get("rcept_no")}).setdefault(r.get("fs_div"), {})
                if k not in d:
                    d[k] = [num(r.get(c)) for c in COLS]
        if miss:
            print("not saved, missing chunks", y, rp, miss, flush=True)
            continue
        f.write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(y, rp, len(res), flush=True)


def run_full(shard, shards):
    out = ROOT / "full"
    out.mkdir(parents=True, exist_ok=True)
    corp = {t: c for t, c, _ in json.loads((ROOT / "companies.json").read_text(encoding="utf-8"))}
    now = json.loads((ROOT / "multi" / "2026_11014.json").read_text(encoding="utf-8"))
    ann = json.loads((ROOT / "multi" / "2025_11011.json").read_text(encoding="utf-8"))
    todo = [t for t in sorted(now) if t in ann][shard::shards]
    f = out / f"{shard}.jsonl"
    done = {json.loads(x)["t"] for x in f.read_text(encoding="utf-8").splitlines()} if f.exists() else set()
    with f.open("a", encoding="utf-8") as h:
        for t in todo:
            if t in done:
                continue
            fs = "CFS" if "CFS" in ann[t] else "OFS"
            try:
                obj = dart.api("fnlttSinglAcntAll.json", corp_code=corp[t], bsns_year="2025", reprt_code="11011", fs_div=fs)
            except dart.Blocked as e:
                print("blocked", e, flush=True)
                break
            except RuntimeError as e:
                print("fail", t, e, flush=True)
                continue
            rows, rc = [], None
            for r in obj.get("list") or []:
                a = r.get("account_id") or ""
                rc = rc or r.get("rcept_no")
                if r.get("sj_div") in ("BS", "IS", "CIS", "CF") and KEEP.search(a):
                    v = [float(str(x).replace(",", "")) if re.fullmatch(r"-?[\d,]+(\.\d+)?", str(x or "")) else None
                         for x in (r.get("thstrm_amount"), r.get("frmtrm_amount"), r.get("bfefrmtrm_amount"))]
                    if any(x is not None for x in v):
                        rows.append([r["sj_div"], a, *v])
            h.write(json.dumps({"t": t, "fs": fs, "rcept": rc, "rows": rows}, separators=(",", ":")) + "\n")
            h.flush()
    print("done", shard, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["multi", "full"])
    ap.add_argument("--shard", type=int, default=0)
    ap.add_argument("--shards", type=int, default=1)
    a = ap.parse_args()
    run_multi(a.shard, a.shards) if a.stage == "multi" else run_full(a.shard, a.shards)
