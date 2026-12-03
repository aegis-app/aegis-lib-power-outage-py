"""停電情報ページの変換 (電力会社 → 構造化データ) (Python 版)。

Node 版 aegis-lib-power-outage の convert.ts の移植。公開関数・
検証規則・失敗理由の文面は Node 版と一致させ、同一フィクスチャに
対する出力の一致を tests/test_contract.py で固定している
(言語間契約)。

📌 一般送配電事業者が公開する停電情報は、気象庁XML のような統一
形式が無く、事業者ごとに静的 HTML / 静的データファイルの形で
公開されている。本モジュールは事業者ごとのパーサを持ち、県単位の
「市区町村 → (地区)」構造へそろえる (判断記録 27)。
📌 解釈健全性 (parse-health) が要: ページの形が変わって市区町村
数が基準から大きく外れた場合は ok=False を返し、呼び出し側
(source) はその県の更新を見送る。壊れた解釈を「全復旧」と誤読
させないための番人である。
📌 基準件数は 2026-12-02 に実ページで確認した値。市区町村の
統廃合や掲載範囲の変更で正当に前後しうるため、判定には幅を
持たせる (count_deviation_ok)。

⚠️ JavaScript との表現差 (契約テストで固定している範囲外):
- 正規表現の \\d は JavaScript と同じ ASCII 数字に限定するため
  [0-9] と書いている (Python の \\d は全角数字にも一致するため)
- JSON の NaN / Infinity リテラルは JavaScript の JSON.parse と
  同様に解釈失敗とする (Python の json は既定で受け付けるため
  parse_constant で弾く)
- parse_hepco_page の now_ms 既定値は呼び出し時点の現在時刻
  (Node 版の Date.now() と同じ)
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass
from typing import Generic, TypeVar

from .types import (
    HouseholdCount,
    KansaiAreaNode,
    ParsedDistrict,
    ParsedMunicipality,
    ParsedPrefectureOutage,
)

T = TypeVar("T")


def _serialize(value: object) -> object:
    if hasattr(value, "to_dict"):
        return value.to_dict()  # type: ignore[attr-defined]
    if isinstance(value, list):
        return [_serialize(v) for v in value]
    if isinstance(value, dict):
        return {k: _serialize(v) for k, v in value.items()}
    return value


@dataclass
class OutageParse(Generic[T]):
    """パース結果 (Node 版の判別共用体 {ok, value} | {ok, reason} 相当)。"""

    ok: bool
    value: T | None = None
    reason: str | None = None

    def to_dict(self) -> dict:
        if self.ok:
            return {"ok": True, "value": _serialize(self.value)}
        return {"ok": False, "reason": self.reason}


def _fail(reason: str) -> OutageParse:
    return OutageParse(ok=False, reason=reason)


def count_deviation_ok(actual: int, expected: int) -> bool:
    """件数の基準乖離チェック (統廃合などの正当な変動は許す)。"""
    tolerance = max(3, math.ceil(expected * 0.25))
    return abs(actual - expected) <= tolerance


def sum_known(
    municipalities: list[ParsedMunicipality],
) -> int | None:
    """数値が取れた市区町村だけの合計 (1件も無ければ None)。"""
    total: int | None = None
    for m in municipalities:
        if m.households is not None:
            total = (total or 0) + m.households
    return total


def format_household_label(
    households: int,
    less_than: bool,
    unit: str,
    approx: bool,
) -> str:
    """戸数の表示文字列を作る (例: 約1,200戸 / 10戸未満)。

    数値だけの出典から生成するラベルの単位は、全事業者で
    「戸」に統一する (監査 F9: 合計の「軒」と市区町村の「戸」の混在解消)。
    """
    if households <= 0:
        return ""
    return (
        f"{'約' if approx else ''}{households:,}{unit}"
        f"{'未満' if less_than else ''}"
    )


def parse_household_label(
    raw: str,
    default_unit: str = "戸",
) -> HouseholdCount:
    """戸数表記 ("約200軒" / "10戸未満" / "-" など) を解釈する。

    解釈できない文字列は households=None (呼び出し側は原則として
    解釈健全性の失敗として扱う)。"-" や空は出典各社の「0」表記
    として 0 に読む。
    """
    text = re.sub(r"[\s　]+", "", raw)
    if text in ("", "-", "―"):
        return HouseholdCount(households=0, label="", less_than=False)
    body = text
    less_than = False
    if body.endswith("未満"):
        less_than = True
        body = body[:-2]
    unit = default_unit
    if body.endswith("軒") or body.endswith("戸"):
        unit = body[-1]
        body = body[:-1]
    approx = False
    if body.startswith("約"):
        approx = True
        body = body[1:]
    digits = body.replace(",", "")
    if not re.fullmatch(r"[0-9]+", digits):
        return HouseholdCount(households=None, label=raw.strip(), less_than=False)
    households = int(digits)
    return HouseholdCount(
        households=households,
        label=format_household_label(households, less_than, unit, approx),
        less_than=less_than,
    )


def jst_iso(year: int, month: int, day: int, hour: int, minute: int) -> str:
    """JST の ISO 8601 文字列を作る。"""
    return (
        f"{year}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00+09:00"
    )


_JAPANESE_DATETIME_RE = re.compile(
    r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日\s*([0-9]{1,2})[時:]([0-9]{1,2})分?"
)


def parse_japanese_datetime(text: str) -> str | None:
    """"2026年12月2日 18:35 現在" 形式の日時を ISO 化する (取れなければ None)。"""
    m = _JAPANESE_DATETIME_RE.search(text)
    if not m:
        return None
    return jst_iso(
        int(m.group(1)), int(m.group(2)), int(m.group(3)),
        int(m.group(4)), int(m.group(5)),
    )


def _cell_text(html: str) -> str:
    """セルの HTML をテキスト化する。"""
    text = re.sub(r"<br\s*/?>", " ", html)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ")
    text = text.replace("&amp;", "&")
    text = text.replace("&lt;", "<")
    text = text.replace("&gt;", ">")
    return re.sub(r"\s+", " ", text).strip()


def table_rows(html: str) -> list[list[str]]:
    """HTML テーブルを行×セルのテキストへ落とす (素朴な表向け)。"""
    rows: list[list[str]] = []
    for tr in re.finditer(r"<tr[^>]*>([\s\S]*?)</tr>", html):
        cells = [
            _cell_text(td.group(1))
            for td in re.finditer(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr.group(1))
        ]
        if cells:
            rows.append(cells)
    return rows


# ==========================================
# 🗼 東京電力パワーグリッド
# ==========================================
# 📌 人間向けページの表は静的 HTML では軒数セルが "-" の仮置きで、
# 実際の値はページの JS が地域別 XML (flash/xml/) から埋める。
# 📌 XML の取得には、サイト自身の JS が公開する Cookie
# (teideninfo-auth) が要る。値はサイトが全訪問者へ配る固定値で
# 秘密情報ではない (判断記録 30)。
# 📌 構造 (県別・市区町村別とも同型):
#   <東京電力停電情報>
#     <タイトル>千葉県</タイトル>
#     <停電軒数>20</停電軒数>        県別では県合計
#     <更新日時>202612022244</更新日時>  (YYYYMMDDHHmm、JST)
#     <エリア コード="12226000000">  県別では市区町村、
#       <名前>富津市</名前>           市区町村別では地区
#       <停電軒数>20</停電軒数>      停電が無い地域には要素自体が無い (= 0)
#     </エリア>
#   </東京電力停電情報>
# 県別 XML のエリアのコード (11桁) がそのまま市区町村別 XML の
# ファイル名になる。

_TEPCO_UPDATED_RE = re.compile(
    r"<更新日時>([0-9]{4})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})</更新日時>"
)


def parse_tepco_updated_at(xml: str) -> str | None:
    """東京電力の <更新日時> (YYYYMMDDHHmm) を ISO 化する。"""
    m = _TEPCO_UPDATED_RE.search(xml)
    if not m:
        return None
    return jst_iso(
        int(m.group(1)), int(m.group(2)), int(m.group(3)),
        int(m.group(4)), int(m.group(5)),
    )


def _tepco_households(body: str) -> int | None:
    """東京電力 XML の <停電軒数> を読む。要素が無い地域は 0。

    数値でない値が入っていたら解釈健全性の失敗として None を返す。
    """
    m = re.search(r"<停電軒数>([^<]*)</停電軒数>", body)
    if not m:
        return 0
    text = m.group(1).strip()
    if not re.fullmatch(r"[0-9]+", text):
        return None
    return int(text)


def parse_tepco_pref_xml(
    xml: str,
    expected_units: int,
) -> OutageParse[ParsedPrefectureOutage]:
    """県別 XML を県単位の結果へ落とす。市区町村の detail_ref には
    市区町村別 XML のファイル名になる地域コード (11桁) を入れる。
    """
    if "<東京電力停電情報>" not in xml:
        return _fail("東京電力: 県別 XML のルート要素がありません")
    municipalities: list[ParsedMunicipality] = []
    for m in re.finditer(r'<エリア コード="([0-9]{11})">([\s\S]*?)</エリア>', xml):
        name_match = re.search(r"<名前>([^<]+)</名前>", m.group(2))
        name = name_match.group(1).strip() if name_match else ""
        if not name:
            return _fail(f"東京電力: コード {m.group(1)} のエリアに名前がありません")
        households = _tepco_households(m.group(2))
        if households is None:
            return _fail(f"東京電力: {name} の停電軒数を解釈できません")
        municipalities.append(
            ParsedMunicipality(
                name=name,
                households=households,
                households_label=format_household_label(households, False, "戸", True),
                less_than=False,
                detail_ref=m.group(1),
            )
        )
    if len(municipalities) < 10:
        return _fail(
            f"東京電力: 市区町村が {len(municipalities)} 件しか取れませんでした"
        )
    if not count_deviation_ok(len(municipalities), expected_units):
        return _fail(
            f"東京電力: 市区町村数が基準 {expected_units} から大きく外れています "
            f"({len(municipalities)} 件)"
        )
    # 🔢 県合計は最初の <エリア> より前にあるルート直下の
    # <停電軒数>。取れなければ市区町村の合計で代替する
    head = xml.split("<エリア")[0]
    root_count = re.search(r"<停電軒数>([0-9]+)</停電軒数>", head)
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=municipalities,
            total_households=(
                int(root_count.group(1)) if root_count else sum_known(municipalities)
            ),
            reported_at=parse_tepco_updated_at(xml),
        ),
    )


def parse_tepco_city_xml(xml: str) -> OutageParse[list[ParsedDistrict]]:
    """市区町村別 XML を地区一覧へ落とす (形が想定と違う場合は
    地区なしとして扱えるよう、呼び出し側で失敗を吸収する)。
    """
    if "<東京電力停電情報>" not in xml:
        return _fail("東京電力: 市区町村別 XML のルート要素がありません")
    districts: list[ParsedDistrict] = []
    for m in re.finditer(r'<エリア コード="[0-9]+">([\s\S]*?)</エリア>', xml):
        name_match = re.search(r"<名前>([^<]+)</名前>", m.group(1))
        name = name_match.group(1).strip() if name_match else ""
        if not name:
            return _fail("東京電力: 市区町村別 XML のエリアに名前がありません")
        households = _tepco_households(m.group(1))
        if households is None:
            return _fail(f"東京電力: {name} の停電軒数を解釈できません")
        districts.append(
            ParsedDistrict(
                name=name,
                households=households,
                households_label=format_household_label(households, False, "戸", True),
                less_than=False,
            )
        )
    if not districts:
        return _fail("東京電力: 市区町村別 XML に地区がありません")
    return OutageParse(ok=True, value=districts)


# ==========================================
# 🏔️ 北海道電力ネットワーク
# ==========================================
# 📌 全道1ページ (teiden-info.hepco.co.jp/municipality.html)。
# 停電が無いときは「現在、停電は発生しておりません」の明示があり、
# あるときは 市区町村名|現在の停電戸数|現在停電中の住所 の表になる。
# 住所は郡・市区町村名を除いた残りを地区として持つ (戸数は無い)。
def parse_hepco_page(
    html: str,
    now_ms: int | None = None,
) -> OutageParse[ParsedPrefectureOutage]:
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    reported_at = _parse_hepco_updated_at(html, now_ms)
    if "現在、停電は発生しておりません" in html:
        return OutageParse(
            ok=True,
            value=ParsedPrefectureOutage(
                municipalities=[], total_households=0, reported_at=reported_at
            ),
        )
    rows = table_rows(html)
    header_idx = next(
        (
            i
            for i, r in enumerate(rows)
            if any("市区町村名" in c for c in r) and any("停電戸数" in c for c in r)
        ),
        -1,
    )
    if header_idx < 0:
        return _fail("停電市区町村表の見出しが見つかりません")
    municipalities: list[ParsedMunicipality] = []
    for row in rows[header_idx + 1:]:
        if len(row) < 2 or not row[0]:
            continue
        count = parse_household_label(row[1], "戸")
        if count.households is None:
            return _fail(f"戸数を解釈できません: {row[1]}")
        districts: list[ParsedDistrict] | None = None
        if len(row) > 2 and row[2]:
            built = []
            for addr in re.split(r"[、,]", row[2]):
                addr = addr.strip()
                if not addr:
                    continue
                at = addr.find(row[0])
                built.append(
                    ParsedDistrict(
                        name=addr[at + len(row[0]):] if at >= 0 else addr,
                        households=None,
                        households_label="",
                        less_than=False,
                    )
                )
            districts = built if built else None
        municipalities.append(
            ParsedMunicipality(
                name=row[0],
                households=count.households,
                households_label=count.label,
                less_than=count.less_than,
                districts=districts,
            )
        )
    if not municipalities:
        return _fail("停電市区町村表に行がありません")
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=municipalities,
            total_households=sum_known(municipalities),
            reported_at=reported_at,
        ),
    )


def _parse_hepco_updated_at(html: str, now_ms: int) -> str | None:
    """北海道電力の「M月D日 H時MM分現在」(年なし) を ISO 化する。"""
    import calendar

    m = re.search(
        r"([0-9]{1,2})月([0-9]{1,2})日\s*([0-9]{1,2})時([0-9]{1,2})分現在", html
    )
    if not m:
        return None
    # 📅 年は JST の現在年。未来日になる場合は前年とみなす
    jst_now_ms = now_ms + 9 * 60 * 60 * 1000
    year = time.gmtime(jst_now_ms // 1000).tm_year
    candidate = calendar.timegm((year, int(m.group(1)), int(m.group(2)), 0, 0, 0, 0, 0, 0)) * 1000
    if candidate - now_ms > 24 * 60 * 60 * 1000:
        year -= 1
    return jst_iso(
        year, int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    )


# ==========================================
# 🏔️ 北陸電力送配電
# ==========================================
# 📌 県別ページに全市区町村の行 (data-href に地区詳細ページへの
# リンク、td.marea が市区町村名、div.kosu が戸数。空 = 0) が並ぶ。
# 県全域の合計行は data-href を持たないため自然に除外される。
_HOKURIKU_ROW_RE = re.compile(
    r'<tr\s+data-href="(otj050_[^"]+)"><td class="marea">([^<]+)</a></td>'
    r'\s*<td><div class="kosu">([^<]*)</div></td>'
)


def parse_hokuriku_page(
    html: str,
    expected_units: int,
) -> OutageParse[ParsedPrefectureOutage]:
    municipalities: list[ParsedMunicipality] = []
    for m in _HOKURIKU_ROW_RE.finditer(html):
        count = parse_household_label(m.group(3), "戸")
        if count.households is None:
            return _fail(f"戸数を解釈できません: {m.group(3)}")
        municipalities.append(
            ParsedMunicipality(
                name=m.group(2).strip(),
                households=count.households,
                households_label=count.label,
                less_than=count.less_than,
                detail_ref=m.group(1),
            )
        )
    if not municipalities:
        return _fail("市区町村行が取れませんでした")
    if not count_deviation_ok(len(municipalities), expected_units):
        return _fail(
            f"市区町村数が基準 {expected_units} から大きく外れています "
            f"({len(municipalities)} 件)"
        )
    # 🕐 時刻は実ページでは "2026/12/02 22:45&nbsp;現在" と
    # エンティティ区切りで出るため、空白系エンティティを通常の
    # 空白へ置き換えてから探す (判断記録 30)
    time_text = re.sub(r"&nbsp;|&#0*160;|&#x0*[aA]0;", " ", html)
    time_match = re.search(
        r"([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})\s+([0-9]{1,2}):([0-9]{2})\s*現在",
        time_text,
    )
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=municipalities,
            total_households=sum_known(municipalities),
            reported_at=(
                jst_iso(
                    int(time_match.group(1)), int(time_match.group(2)),
                    int(time_match.group(3)), int(time_match.group(4)),
                    int(time_match.group(5)),
                )
                if time_match
                else None
            ),
        ),
    )


def parse_hokuriku_district_page(
    html: str,
) -> OutageParse[list[ParsedDistrict]]:
    """北陸の地区詳細ページ (町域名|発生日時|停電戸数|…) を地区別に
    集約する。同じ町域に複数の事故がある場合は戸数を合算する。
    """
    rows = table_rows(html)
    header_idx = next(
        (i for i, r in enumerate(rows) if r and "町域名" in r[0]),
        -1,
    )
    if header_idx < 0:
        return _fail("地区別表の見出しが見つかりません")
    by_name: dict[str, dict] = {}
    for row in rows[header_idx + 1:]:
        if len(row) < 3 or not row[0]:
            continue
        count = parse_household_label(row[2], "戸")
        if count.households is None:
            continue
        prev = by_name.get(row[0])
        if prev is not None:
            prev["households"] += count.households
            prev["less_than"] = prev["less_than"] or count.less_than
            prev["approx"] = prev["approx"] or count.label.startswith("約")
            prev["rows"] += 1
        else:
            by_name[row[0]] = {
                "households": count.households,
                "less_than": count.less_than,
                "approx": count.label.startswith("約"),
                "rows": 1,
            }
    districts: list[ParsedDistrict] = []
    for name, v in by_name.items():
        # 📌 複数行の合算値に「未満」は付けない (合計は上限値では
        # なくなるため)。未満が残るのは単一行の場合だけ
        less_than = v["rows"] == 1 and v["less_than"]
        districts.append(
            ParsedDistrict(
                name=name,
                households=v["households"],
                households_label=format_household_label(
                    v["households"], less_than, "戸", v["approx"]
                ),
                less_than=less_than,
            )
        )
    return OutageParse(ok=True, value=districts)


# ==========================================
# 🌊 四国電力送配電
# ==========================================
# 📌 県別ページ。停電が無いときは「停電情報はありません」の明示。
# あるときは事故単位のブロック (div.teiden_cont.detail) が並び、
# 各ブロックに見出しの停電戸数と 市区町村|町域 の表がある。表の
# 市区町村が「―」の行は地域未特定として県合計にだけ数える。
# 📌 市区町村別戸数は事故単位でしか出ないため、単一市区町村の
# 事故はその市区町村へ、複数市区町村にまたがる事故は県合計へ
# のみ数え、関係市区町村は戸数 None (地区のみ) で載せる。
def parse_yonden_page(html: str) -> OutageParse[ParsedPrefectureOutage]:
    pubdate = re.search(r'pubdate">([^<]+)<', html)
    reported_at = parse_japanese_datetime(pubdate.group(1)) if pubdate else None
    # 🛡️ 解釈健全性の番人 (判断記録 30): 四国は市区町村数の基準を
    # 持たないため、「停電なし」と言えるのは定型文があり、かつ
    # 戸数の入った事故ブロックが1つも無いときに限る。定型文と
    # 実データが同居する矛盾は失敗として検出する
    has_outage_rows = re.search(r"<em>停電戸数</em><i>[^<]+</i>", html) is not None
    if "停電情報はありません" in html:
        if has_outage_rows:
            return _fail(
                "四国電力: 「停電情報はありません」と戸数のある事故ブロックが同居しています"
            )
        return OutageParse(
            ok=True,
            value=ParsedPrefectureOutage(
                municipalities=[], total_households=0, reported_at=reported_at
            ),
        )
    blocks = html.split('<div class="teiden_cont detail">')[1:]
    if not blocks:
        return _fail("停電情報ブロックが見つかりません")
    total = 0
    by_city: dict[str, ParsedMunicipality] = {}
    # 🔢 市区町村ごとに戸数が帰属した事故の件数 (未満表記の扱い用)
    contributions: dict[str, int] = {}

    def ensure(name: str) -> ParsedMunicipality:
        muni = by_city.get(name)
        if muni is None:
            muni = ParsedMunicipality(
                name=name, households=None, households_label="", less_than=False
            )
            by_city[name] = muni
        return muni

    for block in blocks:
        count_match = re.search(r"<em>停電戸数</em><i>([^<]+)</i>", block)
        if not count_match:
            return _fail("事故ブロックに停電戸数がありません")
        incident = parse_household_label(count_match.group(1), "戸")
        if incident.households is None:
            return _fail(f"停電戸数を解釈できません: {count_match.group(1)}")
        total += incident.households
        if 'class="city"' not in block:
            return _fail("事故ブロックに地域表がありません")
        cities = []
        for mm in re.finditer(
            r'<td class="city">([^<]*)</td>\s*<td class="town">([\s\S]*?)</td>',
            block,
        ):
            towns_text = re.sub(r"<!--[\s\S]*?-->", "", mm.group(2))
            towns_text = re.sub(r"<[^>]+>", "", towns_text)
            towns = [
                t
                for t in (
                    re.sub(r"[\s　]+", " ", t).strip()
                    for t in re.split(r"[、,]", towns_text)
                )
                if t
            ]
            cities.append((mm.group(1).strip(), towns))
        cities = [(c, t) for c, t in cities if c and c != "―"]

        def add_towns(muni: ParsedMunicipality, towns: list[str]) -> None:
            if not towns:
                return
            muni.districts = [
                *(muni.districts or []),
                *(
                    ParsedDistrict(
                        name=t, households=None, households_label="", less_than=False
                    )
                    for t in towns
                ),
            ]

        if len(cities) == 1:
            muni = ensure(cities[0][0])
            muni.households = (muni.households or 0) + incident.households
            muni.less_than = muni.less_than or incident.less_than
            contributions[muni.name] = contributions.get(muni.name, 0) + 1
            add_towns(muni, cities[0][1])
        else:
            for city, towns in cities:
                add_towns(ensure(city), towns)
    municipalities: list[ParsedMunicipality] = []
    for m in by_city.values():
        # 📌 複数事故の合算値に「未満」は付けない (合計は上限値では
        # なくなるため)。未満が残るのは単一事故の場合だけ
        less_than = contributions.get(m.name, 0) == 1 and m.less_than
        m.less_than = less_than
        m.households_label = (
            format_household_label(m.households, less_than, "戸", True)
            if m.households is not None
            else ""
        )
        municipalities.append(m)
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=municipalities,
            total_households=total,
            reported_at=reported_at,
        ),
    )


# ==========================================
# 🌋 九州電力送配電
# ==========================================
# 📌 人間向けページは JS の殻だが、同じ内容を静的 XML で公開して
# いる (www.kyuden.co.jp/td_teiden/xml/)。県別ファイル c<県>.xml が
# 地方一覧を持ち、地方別ファイル <県>_<地方>.xml が市区町村別の
# 戸数を持つ。
def parse_kyuden_region_list_xml(
    xml: str,
) -> OutageParse[list[dict[str, str]]]:
    regions = [
        {"id": m.group(1), "name": m.group(2)}
        for m in re.finditer(
            r"<REGION_ID>([0-9]+)</REGION_ID>\s*<REGION_NAME>([^<]+)</REGION_NAME>",
            xml,
        )
    ]
    if not regions:
        return _fail("地方一覧が取れませんでした")
    return OutageParse(ok=True, value=regions)


def parse_kyuden_release_date(xml: str) -> str | None:
    """九州の RELEASE_DATE (yyyyMMddHHmmss) を ISO 化する。"""
    m = re.search(
        r"<RELEASE_DATE>([0-9]{4})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})([0-9]{2})</RELEASE_DATE>",
        xml,
    )
    if not m:
        return None
    return jst_iso(
        int(m.group(1)), int(m.group(2)), int(m.group(3)),
        int(m.group(4)), int(m.group(5)),
    )


def parse_kyuden_region_xml(
    xml: str,
    expected_cities: int | None,
) -> OutageParse[list[ParsedMunicipality]]:
    """九州の地方別 XML を市区町村一覧へ落とす
    (expected_cities が None の地方は件数基準を持たないため
    乖離チェックをしない)。
    """
    municipalities: list[ParsedMunicipality] = []
    for m in re.finditer(
        r"<DATA>\s*<CITY_ID>([0-9]+)</CITY_ID>\s*<CITY_NAME>([^<]*)</CITY_NAME>"
        r"\s*<BLACKOUT_COUNT>([^<]*)</BLACKOUT_COUNT>",
        xml,
    ):
        count = parse_household_label(m.group(3), "戸")
        if count.households is None:
            return _fail(f"戸数を解釈できません: {m.group(3)}")
        municipalities.append(
            ParsedMunicipality(
                name=m.group(2).strip(),
                households=count.households,
                households_label=count.label,
                less_than=count.less_than,
            )
        )
    if not municipalities:
        return _fail("市区町村が取れませんでした")
    if expected_cities is not None and not count_deviation_ok(
        len(municipalities), expected_cities
    ):
        return _fail(
            f"市区町村数が基準 {expected_cities} から大きく外れています "
            f"({len(municipalities)} 件)"
        )
    return OutageParse(ok=True, value=municipalities)


# ==========================================
# 🌸 東北電力ネットワーク
# ==========================================
# 📌 人間向けページは JS の殻だが、裏側は静的 JSON
# (nw.tohoku-epco.co.jp/teideninfo/blackout/) で、県別ファイルに
# 全市区町村の戸数が入る。市区町村別ファイルには地区別の内訳が
# 入る (0 件のときは空配列)。
def _json_parse(text: str) -> object:
    """JavaScript の JSON.parse と同じ厳しさで JSON を読む。"""
    def _reject(value: str) -> None:
        raise ValueError(f"invalid constant: {value}")

    return json.loads(text, parse_constant=_reject)


def _is_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_tohoku_pref_json(
    text: str,
    pref_code: str,
    expected_units: int,
) -> OutageParse[ParsedPrefectureOutage]:
    try:
        data = _json_parse(text)
    except (ValueError, TypeError):
        return _fail("JSON として解釈できません")
    if not isinstance(data, dict):
        data = {}
    pref_value = data.get("pref_code")
    pref_as_string = (
        pref_value
        if isinstance(pref_value, str)
        else "true"
        if pref_value is True
        else "false"
        if pref_value is False
        else "null"
        if pref_value is None
        else str(pref_value)
    )
    if pref_as_string != pref_code:
        return _fail(f"pref_code が {pref_code} ではありません")
    details = data.get("details")
    if not isinstance(details, list):
        return _fail("details が配列ではありません")
    if not count_deviation_ok(len(details), expected_units):
        return _fail(
            f"市区町村数が基準 {expected_units} から大きく外れています "
            f"({len(details)} 件)"
        )
    municipalities: list[ParsedMunicipality] = []
    for d in details:
        if (
            not isinstance(d, dict)
            or not _is_number(d.get("count"))
            or not isinstance(d.get("name"), str)
        ):
            return _fail("details の要素に name / count がありません")
        count = d["count"]
        municipalities.append(
            ParsedMunicipality(
                name=d["name"],
                households=count,
                households_label=format_household_label(count, False, "戸", True),
                less_than=False,
                detail_ref=d["code"] if isinstance(d.get("code"), str) else None,
            )
        )
    total = data.get("total")
    time_value = data.get("time")
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=municipalities,
            total_households=total if _is_number(total) else sum_known(municipalities),
            reported_at=(
                parse_japanese_datetime(time_value)
                if isinstance(time_value, str)
                else None
            ),
        ),
    )


def parse_tohoku_city_json(text: str) -> OutageParse[list[ParsedDistrict]]:
    """東北の市区町村別 JSON を地区一覧へ落とす (形が想定と違う
    場合は地区なしとして扱えるよう、呼び出し側で失敗を吸収する)。
    """
    try:
        data = _json_parse(text)
    except (ValueError, TypeError):
        return _fail("JSON として解釈できません")
    if not isinstance(data, dict):
        data = {}
    details = data.get("details")
    if not isinstance(details, list):
        return _fail("details が配列ではありません")
    districts: list[ParsedDistrict] = []
    for d in details:
        if not isinstance(d, dict):
            continue
        name = d.get("name")
        if not isinstance(name, str) or not name:
            continue
        households = d["count"] if _is_number(d.get("count")) else None
        districts.append(
            ParsedDistrict(
                name=name,
                households=households,
                households_label=(
                    format_household_label(households, False, "戸", True)
                    if households is not None
                    else ""
                ),
                less_than=False,
            )
        )
    return OutageParse(ok=True, value=districts)


# ==========================================
# 🗻 中部電力パワーグリッド
# ==========================================
# 📌 本体サイトは JS 必須だが、停電戸数の速報ページ
# (teiden.powergrid.chuden.co.jp/p/teiden_kosu/) は
# サーバーレンダリングで、毎正時の断面として 県別セクション
# (h3) ごとに「停電なし」の明示か 市町村別表を持つ。表の列は
# 停電戸数(県別) | 市区町村 | 主な停電地域 | 停電戸数(市町村別)
# で、県別セルのみ rowspan で初行にだけ現れる。
# ⚠️ このページは広域停電のみが対象 (局所的な停電は載らない)。
@dataclass(frozen=True)
class PrefectureName:
    pref_code: str
    pref_name: str


CHUDEN_PREFECTURES: tuple[PrefectureName, ...] = (
    PrefectureName("23", "愛知県"),
    PrefectureName("24", "三重県"),
    PrefectureName("21", "岐阜県"),
    PrefectureName("22", "静岡県"),
    PrefectureName("20", "長野県"),
)


def parse_chuden_page(
    html: str,
) -> OutageParse[dict[str, ParsedPrefectureOutage]]:
    # 🕐 日時は表題の直後にある断面時刻だけを拾う (ページ内の他の
    # 日付に引っ張られないよう、表題以降の範囲で探す)
    title_at = html.find("市町村別停電戸数の記録")
    reported_at = parse_japanese_datetime(
        html[title_at:] if title_at >= 0 else html
    )
    # 📄 県別セクション (h3) ごとに切り分ける
    sections: dict[str, str] = {}
    heads = list(re.finditer(r"<h3>([^<]+)</h3>", html))
    for i, head in enumerate(heads):
        start = head.start()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(html)
        sections[head.group(1).strip()] = html[start:end]
    result: dict[str, ParsedPrefectureOutage] = {}
    for pref in CHUDEN_PREFECTURES:
        section = sections.get(pref.pref_name)
        if section is None:
            return _fail(f"{pref.pref_name} のセクションが見つかりません")
        if "広域にわたる停電は発生しておりません" in section:
            result[pref.pref_code] = ParsedPrefectureOutage(
                municipalities=[], total_households=0, reported_at=reported_at
            )
            continue
        table_match = re.search(
            r'<table class="chikitable"[^>]*>([\s\S]*?)</table>', section
        )
        if not table_match:
            return _fail(
                f"{pref.pref_name} に停電表も「停電なし」の明示もありません"
            )
        rows = table_rows(table_match.group(1))
        if len(rows) < 2 or not any("市町村別" in c for c in rows[0]):
            return _fail(f"{pref.pref_name} の停電表の形が想定と違います")
        municipalities: list[ParsedMunicipality] = []
        pref_total: int | None = None
        for row in rows[1:]:
            if len(row) == 4:
                total_count = parse_household_label(row[0], "戸")
                pref_total = total_count.households
                muni_name, district_text, count_text = row[1], row[2], row[3]
            elif len(row) == 3:
                muni_name, district_text, count_text = row
            else:
                return _fail(
                    f"{pref.pref_name} の停電表の列数が想定と違います ({len(row)})"
                )
            count = parse_household_label(count_text, "戸")
            if count.households is None:
                return _fail(f"戸数を解釈できません: {count_text}")
            districts = [
                ParsedDistrict(
                    name=name, households=None, households_label="", less_than=False
                )
                for name in (
                    s.strip() for s in re.split(r"[、,]", district_text)
                )
                if name
            ]
            municipalities.append(
                ParsedMunicipality(
                    name=muni_name,
                    households=count.households,
                    households_label=count.label,
                    less_than=count.less_than,
                    districts=districts if districts else None,
                )
            )
        if not municipalities:
            return _fail(f"{pref.pref_name} の停電表に行がありません")
        result[pref.pref_code] = ParsedPrefectureOutage(
            municipalities=municipalities,
            total_households=(
                pref_total if pref_total is not None else sum_known(municipalities)
            ),
            reported_at=reported_at,
        )
    return OutageParse(ok=True, value=result)


# ==========================================
# 🐙 関西電力送配電
# ==========================================
# 📌 人間向けは Vue アプリだが、アプリ本体が axios で読む先は
# 静的 JSON 群だった:
#   /interchange/teiden-info/ja/00.json          全域の木
#   /interchange/teiden-info/ja/<県コード>.json  県の木
#   /interchange/teiden-info/ja/<市コード>.json  政令市の区の木
#   /interchange/teiden-info/ja/lastmodified-HP.json  {datetime}
# 📌 各ノードは { code, name, number, lessthan, children }。
# number は軒数 (未集計は None)、lessthan は「10軒未満」の印。
# 表示側の translateNum は number<10 または lessthan=1 を
# 「10軒未満」と訳す。こちらも閾値の規則は同じに寄せるが、
# 単位は生成ラベルの統一 (監査 F9) で「戸」とする。
# 📌 木は停電中の地域だけが載る (00.json が {} = 全域停電なし)。
# 県別ファイルはその県に停電があるときだけ生成されるようで、
# 停電のない県のファイルは 404 になることがある (実測)。

# 🗾 供給区域の県コード (表示順はサイトの府県ボタン順)
KANSAI_PREFECTURE_CODES: tuple[str, ...] = (
    "27",  # 大阪府
    "26",  # 京都府
    "28",  # 兵庫県
    "29",  # 奈良県
    "30",  # 和歌山県
    "25",  # 滋賀県
    "18",  # 福井県 (一部)
    "21",  # 岐阜県 (一部)
    "24",  # 三重県 (一部)
)

# 🏙️ 政令市 (市別 JSON に区の木がある)
KANSAI_WARD_CITY_CODES: tuple[str, ...] = (
    "26100",  # 京都市
    "27100",  # 大阪市
    "27140",  # 堺市
    "28100",  # 神戸市
)


def _kansai_household_label(households: int | None, less_than: bool) -> str:
    """関西の戸数表記 (表示側 translateNum と同じ規則)。"""
    if households is None:
        return ""
    if less_than or households < 10:
        return "10戸未満"
    return format_household_label(households, False, "戸", True)


def _kansai_node(raw: object, depth: int) -> KansaiAreaNode | str:
    """JSON の生ノードを検証して KansaiAreaNode へ寄せる
    (形が崩れていたら解釈健全性の失敗として理由 (str) を返す)。
    """
    if not isinstance(raw, dict):
        return "ノードがオブジェクトではありません"
    if depth > 5:
        return "木が深すぎます"
    code = raw.get("code")
    if not isinstance(code, str) or code == "":
        return "ノードに code がありません"
    name = raw.get("name")
    if not isinstance(name, str) or name == "":
        return f"ノード {code} に name がありません"
    households: int | None = None
    number = raw.get("number")
    if number is not None:
        if not _is_number(number) or not math.isfinite(number) or number < 0:
            return f"ノード {code} の number が数値ではありません"
        households = number
    less_than = (
        raw.get("lessthan") == 1
        or (households is not None and 0 < households < 10)
    )
    children: list[KansaiAreaNode] = []
    raw_children = raw.get("children")
    if raw_children is not None:
        if not isinstance(raw_children, list):
            return f"ノード {code} の children が配列ではありません"
        for child in raw_children:
            parsed = _kansai_node(child, depth + 1)
            if isinstance(parsed, str):
                return parsed
            children.append(parsed)
    return KansaiAreaNode(
        code=code, name=name, households=households,
        less_than=bool(less_than), children=children,
    )


def parse_kansai_tree(
    text: str,
    expected_code: str,
) -> OutageParse[KansaiAreaNode | None]:
    """関西の木 JSON を解釈する。空オブジェクト {} は「停電なし」
    として value=None で健全。expected_code はルートの code の
    期待値 (全域は "00"、県別は県コード、政令市は市コード)。
    全域ファイルでは子 (県) のコードが供給区域の範囲内かも見る。
    """
    try:
        data = _json_parse(text)
    except (ValueError, TypeError):
        return _fail("関西電力送配電: JSON として解釈できません")
    if not isinstance(data, dict):
        return _fail("関西電力送配電: ルートがオブジェクトではありません")
    if len(data) == 0:
        return OutageParse(ok=True, value=None)
    parsed = _kansai_node(data, 0)
    if isinstance(parsed, str):
        return _fail(f"関西電力送配電: {parsed}")
    root = parsed
    if root.code != expected_code:
        return _fail(
            f"関西電力送配電: ルートの code が {expected_code} ではありません "
            f"({root.code})"
        )
    if expected_code == "00":
        for pref in root.children:
            if pref.code not in KANSAI_PREFECTURE_CODES:
                return _fail(
                    f"関西電力送配電: 全域ファイルに未知の県コード {pref.code} があります"
                )
    return OutageParse(ok=True, value=root)


def parse_kansai_last_modified(text: str) -> str | None:
    """lastmodified-HP.json ({datetime: "2026-12-02 19:27"}) から
    発表時刻 (JST) を作る。壊れていれば None (補助情報なので
    失敗にしない)。
    """
    try:
        data = _json_parse(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    dt = data.get("datetime")
    if not isinstance(dt, str):
        return None
    m = re.match(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})[ T]([0-9]{2}:[0-9]{2})", dt)
    return f"{m.group(1)}T{m.group(2)}:00+09:00" if m else None


def kansai_tree_to_parsed(
    pref_node: KansaiAreaNode,
    reported_at: str | None,
) -> ParsedPrefectureOutage:
    """県の木を ParsedPrefectureOutage へ寄せる。"""
    municipalities = [
        ParsedMunicipality(
            name=city.name,
            households=city.households,
            households_label=_kansai_household_label(city.households, city.less_than),
            less_than=city.less_than,
            districts=[
                ParsedDistrict(
                    name=d.name,
                    households=d.households,
                    households_label=_kansai_household_label(
                        d.households, d.less_than
                    ),
                    less_than=d.less_than,
                )
                for d in city.children
            ],
        )
        for city in pref_node.children
    ]
    return ParsedPrefectureOutage(
        municipalities=municipalities,
        total_households=(
            pref_node.households
            if pref_node.households is not None
            else sum_known(municipalities)
        ),
        reported_at=reported_at,
    )


# ==========================================
# 🌺 沖縄電力
# ==========================================
# 📌 人間向けは停電マップだが、マップの JS (script.js の
# MapApp.API) が読む先は静的 XML API だった:
#   GET /bosai/api/xml_map_koazaBetsu.php
# 📌 構造: ルート <pref_okinawa>、<result_type> が 0 でなければ
# 応答エラー。停電が無いときは <area> が1つも無い。停電中の
# 市町村だけが <town> として載り、戸数は要素テキスト
# <power_cut_house>、地区は <oaza> 配下の <koaza> で属性
# k_tdnNum が現在戸数 (表示側は 9 以下を「10戸未満」に丸める。
# 小字名に「丁目」を含むときは大字名を前置して表示する)。
# 📌 災害時 (台風) は <cmn_disaster_flg> が 1 になり、戸数は
# _disa 系の要素、対象は disaster_flg=1 の市町村だけになる。
def _xml_attrs(attr_text: str) -> dict[str, str]:
    """XML の属性並びを辞書へ読む。"""
    return {
        m.group(1): _decode_xml_entities(m.group(2))
        for m in re.finditer(r'([A-Za-z0-9_-]+)="([^"]*)"', attr_text)
    }


def _decode_xml_entities(text: str) -> str:
    return (
        text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&apos;", "'")
        .replace("&amp;", "&")
    )


def _parse_count_text(text: str | None) -> int | None:
    """カンマ区切りの数値テキストを読む (読めなければ None)。"""
    if text is None:
        return None
    cleaned = text.replace(",", "").strip()
    if not re.fullmatch(r"[0-9]+", cleaned):
        return None
    return int(cleaned)


_OKIDEN_DATETIME_RE = re.compile(
    r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日\s*([0-9]{1,2})時(?:([0-9]{1,2})分)?"
)


def parse_okiden_datetime(text: str) -> str | None:
    """沖縄の datetime (例: 2026年12月2日 19時現在) を ISO 化する。
    現在の断面では「現在の停電状況」というラベルが入るため、
    日時に読めなければ None。
    """
    m = _OKIDEN_DATETIME_RE.search(text)
    if not m:
        return None
    return jst_iso(
        int(m.group(1)), int(m.group(2)), int(m.group(3)),
        int(m.group(4)), int(m.group(5) or 0),
    )


def parse_okiden_map_xml(xml: str) -> OutageParse[ParsedPrefectureOutage]:
    """沖縄電力の地図 XML を解釈する (県は沖縄県のみ)。"""
    result_type = re.search(r"<result_type>([0-9]+)</result_type>", xml)
    if not result_type:
        return _fail("沖縄電力: result_type がありません")
    if result_type.group(1) != "0":
        return _fail(
            f"沖縄電力: result_type が 0 ではありません ({result_type.group(1)})"
        )
    disaster = "<cmn_disaster_flg>1</cmn_disaster_flg>" in xml
    total_tag = "pref_power_cut_house_disa" if disaster else "pref_power_cut_house"
    total_match = re.search(rf"<{total_tag}>([^<]*)</{total_tag}>", xml)
    total = _parse_count_text(total_match.group(1) if total_match else None)
    if total is None:
        return _fail(f"沖縄電力: {total_tag} が数値として読めません")
    datetime_match = re.search(r"<datetime>([^<]*)</datetime>", xml)
    reported_at = parse_okiden_datetime(
        datetime_match.group(1) if datetime_match else ""
    )

    town_tag = "power_cut_house_disa" if disaster else "power_cut_house"
    municipalities: list[ParsedMunicipality] = []
    for town_match in re.finditer(r"<town\s+([^>]*)>([\s\S]*?)</town>", xml):
        attrs = _xml_attrs(town_match.group(1))
        body = town_match.group(2)
        name = attrs.get("name")
        if not name:
            return _fail("沖縄電力: town に name がありません")
        # 災害時は disaster_flg=1 の市町村だけが対象 (アプリと同じ)
        if disaster and attrs.get("disaster_flg") != "1":
            continue
        count_match = re.search(rf"<{town_tag}>([^<]*)</{town_tag}>", body)
        households = _parse_count_text(
            count_match.group(1) if count_match else None
        )
        if households is None:
            return _fail(
                f"沖縄電力: {name} の {town_tag} が数値として読めません"
            )
        # 地区は小字単位 (k_tdnNum が現在戸数。0 は復旧済みとして除く)
        districts: list[ParsedDistrict] = []
        for oaza_match in re.finditer(r"<oaza\s+([^>]*)>([\s\S]*?)</oaza>", body):
            oaza_name = _xml_attrs(oaza_match.group(1)).get("name") or ""
            for koaza_match in re.finditer(
                r"<koaza\s+([^>]*?)/?>", oaza_match.group(2)
            ):
                k_attrs = _xml_attrs(koaza_match.group(1))
                koaza_name = k_attrs.get("name")
                if not koaza_name:
                    continue
                k_households = _parse_count_text(k_attrs.get("k_tdnNum"))
                if k_households == 0:
                    continue
                less_than = k_households is not None and k_households <= 9
                districts.append(
                    ParsedDistrict(
                        name=(
                            oaza_name + koaza_name
                            if "丁目" in koaza_name
                            else koaza_name
                        ),
                        households=k_households,
                        households_label=(
                            ""
                            if k_households is None
                            else "10戸未満"
                            if less_than
                            else format_household_label(
                                k_households, False, "戸", True
                            )
                        ),
                        less_than=less_than,
                    )
                )
        municipalities.append(
            ParsedMunicipality(
                name=name,
                households=households,
                households_label=(
                    ""
                    if households == 0
                    else format_household_label(households, False, "戸", True)
                ),
                less_than=False,
                districts=districts,
            )
        )

    active = [
        m for m in municipalities if m.households is None or m.households > 0
    ]
    if total > 0 and not active:
        return _fail("沖縄電力: 県合計は停電ありですが市町村が1つも取れません")
    if total == 0 and active:
        return _fail("沖縄電力: 県合計が 0 なのに停電中の市町村があります")
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=active, total_households=total, reported_at=reported_at
        ),
    )


# ==========================================
# ⚡ 中国電力ネットワーク
# ==========================================
# 📌 県別ページ (www.teideninfo.energia.co.jp/LWC312<県コード
# 2桁>.html、対象 5県)。2026-12-03 05:29 の山口県周南市 約170戸
# の実停電を捕捉して構造が確定した (判断記録 34)。表の形:
#   - 停電なし: 県別表そのものが無く、サイドパネルに
#     「現在発生中の<br>停電はありません。」だけが出る
#   - 停電あり: p-table-list 表 (見出し 市区町村名 / 停電戸数)
#     に停電中の市区町村だけが並び、各行は
#     <tr class="js-leanModal p-table-listLink"
#         data-href=".../LWC31050/index/<市区町村コード5桁>">
#     で、市区町村名と「約 N 戸」が同一行に載る
#   - 時刻は「最終更新日時：2026年12月03日 05:35」
# 📌 地区別の内訳は行の data-href 先 (モーダル) を素の GET で
# 取る。モーダルの発生日時・原因の自由文は解釈せず、地区の
# 戸数表だけを読む。
# 📌 この事業者は表に載るのが停電中の市区町村だけで、全市区町
# 村の件数基準を持たない。解釈健全性は構造の番人で代える:
# 最終更新日時・県名見出し・(表の見出し / 停電なしの定型文)
# の有無と、定型文と停電行の同居を見る。
def parse_chugoku_pref_page(
    html: str,
    pref_name: str,
) -> OutageParse[ParsedPrefectureOutage]:
    """中国電力ネットワークの県別ページを県単位の結果へ落とす。
    市区町村の detail_ref にはモーダルの市区町村コード (5桁) を入れる。
    """
    updated_at = re.search(
        r"最終更新日時：([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日\s*([0-9]{1,2}):([0-9]{2})",
        html,
    )
    if not updated_at:
        return _fail("中国電力: 最終更新日時がありません")
    title = re.search(
        r'<h4 class="p-main_title p-main_titleList">([^<]+)</h4>', html
    )
    title_text = title.group(1).strip() if title else None
    if title_text != pref_name:
        return _fail(
            f"中国電力: 県名の見出しが {pref_name} ではありません "
            f"({title_text if title_text is not None else 'なし'})"
        )
    # 🛡️ 停電なしの定型文はサイドパネルにあり、途中に <br> が
    # 入るためタグと空白を落としてから見る
    flat_text = re.sub(r"[\s　]+", "", re.sub(r"<[^>]+>", " ", html))
    no_outage = "現在発生中の停電はありません。" in flat_text
    municipalities: list[ParsedMunicipality] = []
    for tr in re.finditer(r"<tr([^>]*)>([\s\S]*?)</tr>", html):
        attrs = tr.group(1)
        if "js-leanModal" not in attrs:
            continue
        href = re.search(
            r'data-href="https://www\.teideninfo\.energia\.co\.jp'
            r'/LWC31050/index/([0-9]{5})"',
            attrs,
        )
        if not href:
            return _fail("中国電力: 停電行にモーダルへの data-href がありません")
        cells = [
            _cell_text(c.group(1))
            for c in re.finditer(r"<td[^>]*>([\s\S]*?)</td>", tr.group(2))
        ]
        if len(cells) < 2 or not cells[0]:
            return _fail("中国電力: 停電行のセルが想定と違います")
        count = parse_household_label(cells[1], "戸")
        if count.households is None:
            return _fail(
                f"中国電力: {cells[0]} の戸数を解釈できません: {cells[1]}"
            )
        municipalities.append(
            ParsedMunicipality(
                name=cells[0],
                households=count.households,
                households_label=count.label,
                less_than=count.less_than,
                detail_ref=href.group(1),
            )
        )
    # 🛡️ 定型文と停電行の同居は形式変更 (四国と同じ番人)
    if no_outage and municipalities:
        return _fail(
            "中国電力: 「現在発生中の停電はありません」と停電行が同居しています"
        )
    if not no_outage and not municipalities:
        return _fail("中国電力: 停電表も「停電なし」の明示もありません")
    if municipalities and (
        "市区町村名" not in html or "停電戸数" not in html
    ):
        return _fail("中国電力: 停電表の見出しが想定と違います")
    return OutageParse(
        ok=True,
        value=ParsedPrefectureOutage(
            municipalities=municipalities,
            # 📌 停電なしの県は合計 0。停電ありの県は市区町村の合計
            # (sum_known は空リストで None になるため、ここでは
            # 0 へ寄せる)
            total_households=(
                sum_known(municipalities) if municipalities else 0
            ),
            reported_at=jst_iso(
                int(updated_at.group(1)), int(updated_at.group(2)),
                int(updated_at.group(3)), int(updated_at.group(4)),
                int(updated_at.group(5)),
            ),
        ),
    )


def parse_chugoku_modal_page(html: str) -> OutageParse[list[ParsedDistrict]]:
    """中国電力のモーダル (地区別の戸数表) を地区一覧へ落とす。"""
    if '<h3 class="c-modaldiv_title">停電発生状況</h3>' not in html:
        return _fail("中国電力: モーダルの見出しがありません")
    districts: list[ParsedDistrict] = []
    for m in re.finditer(
        r'<td class="p-table-listValue01">([^<]+)</td>'
        r'\s*<td class="R p-table-listValue02">([^<]*)</td>',
        html,
    ):
        count = parse_household_label(m.group(2), "戸")
        if count.households is None:
            return _fail(
                f"中国電力: {m.group(1).strip()} の戸数を解釈できません: {m.group(2)}"
            )
        districts.append(
            ParsedDistrict(
                name=m.group(1).strip(),
                households=count.households,
                households_label=count.label,
                less_than=count.less_than,
            )
        )
    if not districts:
        return _fail("中国電力: モーダルに地区の行がありません")
    return OutageParse(ok=True, value=districts)
