"""공시 원문 텍스트에서 숫자만 읽는다(원문은 저장하지 않음).

- contracts: 체결 공시의 '매출액 대비(%)'(회사가 직접 적은 계약금액 ÷ 최근 매출액), 계약금액, 시작·종료일. 해지 공시는 음수.
- periodic: 사업·반기보고서의 수주잔고 합계(단위 맞춰 백만 원), 가동률 대표값, 첫 제품 가격의 1년 변화.
  python parse_orders.py → orders_parsed.json
"""
import gzip
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORD = HERE / "orders"
NUM = r"-?\d[\d,]*(?:\.\d+)?"
UNIT = {"원": 1e-6, "천원": 1e-3, "백만원": 1.0, "억원": 100.0, "십억원": 1000.0}


def rows(path):
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def num(s):
    try:
        return float(s.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def after(text, label_pat):
    m = re.search(label_pat + r"[^|\n]*\|\s*(" + NUM + r")", text)
    return num(m.group(1)) if m else None


def date_after(text, label):
    m = re.search(label + r"\s*\|\s*(\d{4})[-.년\s]*(\d{1,2})[-.월\s]*(\d{1,2})", text)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def parse_contract(r):
    t = r.get("text") or ""
    nm = r["report_nm"]
    cancel = "해지" in nm
    ratio = after(t, r"매출액\s*대비\s*\(?%\)?")
    amt = after(t, r"(?:해지\s*금액|계약\s*금액(?:\s*총액)?)\s*\(원\)") or after(t, r"계약\s*금액")
    rev = after(t, r"최근\s*매출액\s*\(원\)")
    if ratio is None and amt and rev:
        ratio = amt / rev * 100
    return {"rcept_dt": r["rcept_dt"], "rcept_no": r["rcept_no"], "correction": nm.startswith("[") and "정정" in nm, "cancel": cancel,
            "ratio_pct": ratio, "amount_won": amt, "start": date_after(t, "시작일"), "end": date_after(t, "종료일")}


def cells(win):
    """표 칸이 한 줄에 하나씩 나오는 원문 텍스트를 칸 목록으로."""
    out = []
    for l in (win or "").split("\n"):
        for c in l.split("|"):
            c = c.strip()
            if c:
                out.append(c)
    return out


def is_num(c):
    return re.fullmatch(r"\(?" + NUM + r"\)?\s*%?", c) is not None


def is_blank(c):
    return c in ("-", "－", "―", "—", "&nbsp;") or c == ""


def unit_before(win, pos):
    seg = win[max(0, pos - 800): pos + 200]
    ms = list(re.finditer(r"단위\s*[:：]?\s*(?:[^)\n]{0,10}?)(십억원|백만원|천원|억원|원)", seg))
    return UNIT.get(ms[-1].group(1)) if ms else None


def row_numbers(cs, i):
    """cs[i]가 행 이름일 때, 다음 글자 칸이 나올 때까지의 숫자들."""
    xs = []
    for c in cs[i + 1:i + 40]:
        if is_num(c):
            xs.append(num(c.strip("()% ")))
        elif is_blank(c):
            continue
        else:
            break
    return [x for x in xs if x is not None]


def parse_backlog(win):
    """수주잔고 표의 합계 행 마지막 숫자(=잔고 금액). 합계가 없으면 품목 행마다 마지막 숫자를 더한다. 단위를 맞춰 백만 원."""
    if not win:
        return None
    m = re.search(r"수\s*주\s*잔\s*고|잔\s*고", win)
    if not m:
        return None
    u = unit_before(win, m.start())
    if u is None:
        return None
    cs = cells(win[m.start():m.start() + 6000])
    tot = [i for i, c in enumerate(cs) if re.fullmatch(r"(총\s*)?합\s*계|총\s*계|계", c)]
    for i in tot:
        xs = row_numbers(cs, i)
        if xs:
            v = xs[-1] * u
            return v if v > 0 else None
    vals = []
    for i, c in enumerate(cs):
        if not is_num(c) and not is_blank(c) and len(c) <= 60:
            xs = row_numbers(cs, i)
            if len(xs) >= 2:
                vals.append(xs[-1])
        if len(vals) > 30:
            break
    return sum(vals) * u if vals else None


def parse_util(win):
    if not win:
        return None
    cs = cells(win[:9000])
    for i, c in enumerate(cs):
        if re.search(r"가\s*동\s*률", c):
            near = cs[i + 1:i + 80]
            pct = [num(x.rstrip("% ")) for x in near if re.fullmatch(NUM + r"\s*%", x)]
            pct = [v for v in pct if v is not None and 0 < v <= 150]
            if pct:
                return pct[0]
            dec = [num(x) for x in near if re.fullmatch(r"\d{1,3}\.\d+", x)]
            dec = [v for v in dec if v is not None and 0 < v <= 150]
            if dec:
                return dec[0]
    m = re.search(r"가\s*동\s*률[^\n]{0,40}?(" + NUM + r")\s*%", win)
    v = num(m.group(1)) if m else None
    return v if v is not None and 0 < v <= 150 else None


def period_key(c):
    """머리 칸의 기간 번호: '제67기' → 67, '2024년' → 2024. 없으면 None."""
    m = re.search(r"제\s*(\d+)\s*기", c) or re.search(r"(20\d{2})\s*년?", c)
    return int(m.group(1)) if m else None


def parse_price(win):
    """가격변동추이 표의 첫 제품 행에서 최근 값 대 1년 전 값. 표가 아니라 글이면(앞 600자 안에 '단위' 없음) 읽지 않는다.
    머리 칸이 오래된 해부터 적혀 있으면 마지막 두 값을 쓴다. 변화가 −50%~+100% 밖이면 잘못 읽은 것으로 본다."""
    m0 = re.search(r"단\s*위", win[:600]) if win else None
    if not m0 or "니다" in win[:m0.start()]:  # 표 앞에 설명 글이 오면 '기재 생략' 같은 경우가 많다
        return None
    cs = cells(win[:5000])
    keys = [k for k in (period_key(c) for c in cs[:40] if not is_num(c)) if k is not None]
    ascending = len(keys) >= 2 and keys[0] < keys[1]
    for i, c in enumerate(cs[1:], 1):
        if is_num(c) or is_blank(c) or period_key(c) is not None or re.search(r"단위|품\s*목|구\s*분|가격|산출|기준|회사", c) or len(c) > 40:
            continue
        xs = [x for x in row_numbers(cs, i) if x > 0 and not (1990 <= x <= 2035 and float(x).is_integer())]
        if len(xs) >= 2:
            a, b = (xs[-1], xs[-2]) if ascending else (xs[0], xs[1])
            ch = a / b - 1
            return ch if -0.5 <= ch <= 1.0 else None
    return None


