"""OpenDART 최소 클라이언트. 키는 환경 변수 DART_API_KEY(저장소 비밀값)에서만 읽고, 어디에도 쓰지 않는다.
일시 오류(500/502/503/504)만 최대 3번까지 물러서며 다시 시도하고, 401/403/429와 상태 오류는 바로 멈춘다."""
import html
import http.client
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date

BASE = "https://opendart.fss.or.kr/api/"
KEY = os.environ.get("DART_API_KEY", "").strip()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("OpenDART redirect blocked") from None


class Blocked(RuntimeError):
    """제공처가 막음(401/403/429 또는 한도 상태): 그날 수집을 멈춘다."""


def request(endpoint, **params):
    if not KEY:
        raise RuntimeError("DART_API_KEY is missing")
    query = urllib.parse.urlencode({"crtfc_key": KEY, **params})
    for attempt in range(3):
        try:
            with urllib.request.build_opener(NoRedirect()).open(BASE + endpoint + "?" + query, timeout=90) as r:
                body = r.read()
            time.sleep(0.25)
            return body
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code in (401, 403, 429):
                raise Blocked(f"OpenDART HTTP {code}") from None
            if code not in (500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f"OpenDART HTTP {code}") from None
            time.sleep(5 * 2 ** attempt)
        except (OSError, http.client.HTTPException):  # 연결 끊김·시간 초과 포함
            if attempt == 2:
                raise RuntimeError("OpenDART network error") from None
            time.sleep(5 * 2 ** attempt)


def api(endpoint, **params):
    obj = json.loads(request(endpoint, **params))
    st = obj.get("status")
    if st in ("010", "011", "012", "020", "021", "800", "901"):
        raise Blocked(f"OpenDART status {st}")
    if st not in ("000", "013"):
        raise RuntimeError(f"OpenDART status {st}")
    return obj


def corp_codes():
    with zipfile.ZipFile(io.BytesIO(request("corpCode.xml"))) as z:
        root = ET.fromstring(z.read("CORPCODE.xml"))
    return {e.findtext("stock_code", "").strip(): e.findtext("corp_code") for e in root.findall("list")}


def listing(corp, kind, since):
    out, page = [], 1
    while page <= 80:
        obj = api("list.json", corp_code=corp, bgn_de=since, end_de=date.today().strftime("%Y%m%d"),
                  pblntf_ty=kind, page_no=str(page), page_count="100")
        if obj["status"] != "000":
            break
        out += [(r.get("rcept_dt"), r.get("rcept_no"), " ".join((r.get("report_nm") or "").split())) for r in obj.get("list") or []]
        if page >= int(obj.get("total_page") or 1):
            break
        page += 1
    return out


def _decode(b):
    for enc in ("utf-8", "cp949", "euc-kr"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def document(rcept_no):
    raw = request("document.xml", rcept_no=rcept_no)
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return None
    names = sorted(z.namelist(), key=lambda n: (n != f"{rcept_no}.xml", len(n)))
    return _decode(z.read(names[0])) if names else None


def to_text(x):
    x = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", x)
    x = re.sub(r"(?i)</(p|tr|title|table|li|h\d)>|<br\s*/?>", "\n", x)
    x = re.sub(r"(?i)</t[dh]>", " | ", x)
    x = re.sub(r"<[^>]+>", " ", x)
    x = html.unescape(x)
    x = re.sub(r"[ \t\u00a0]+", " ", x)
    x = re.sub(r"\n\s*\n+", "\n", x)
    return x.strip()


def business_section(xml):
    """사업보고서·반기보고서의 'II. 사업의 내용' 장 텍스트(없으면 전체)."""
    for m in re.finditer(r"(?is)<SECTION-1[^>]*>(.*?)</SECTION-1>", xml):
        t = re.search(r"(?is)<TITLE[^>]*>(.*?)</TITLE>", m.group(1))
        if t and "사업의 내용" in to_text(t.group(1)).replace("  ", " "):
            return to_text(m.group(1))
    return to_text(xml)
