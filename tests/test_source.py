"""テスト: 停電情報の取り込み (巡回・スコープ・健全性) (Python 版)。

Node 版 aegis-lib-power-outage の tests/source.test.ts の鏡像。
実 HTTP は使わず、URL で振り分けるスタブで各事業者の形式に沿った
最小ページを返す。形式の実物確認は変換の契約テスト
(tests/test_contract.py) が担い、ここでは巡回の作法を見る:
- 全県 0 件なら下書きは無く、全スコープが取得済みになる
- 取得失敗・解釈健全性の失敗はそのスコープだけが外れる
  (他の県は通常どおり流れ、失敗スコープは「復旧」に化けない)
"""

import json
import re
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from aegis_lib_power_outage import (
    CHUDEN_PREFECTURES,
    CHUGOKU_PREFECTURES,
    HOKURIKU_PREFECTURES,
    KANSAI_PREFECTURES,
    KYUDEN_PREFECTURES,
    TEPCO_PREFECTURES,
    TOHOKU_PREFECTURES,
    fetch_power_outage_snapshots,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# 🗼 東京電力の最小県別 XML (全市区町村に <停電軒数> なし = 0件)
def tepco_pref_xml(pref_code: str, expected_units: int) -> str:
    areas = "".join(
        f'<エリア コード="{pref_code}{100 + i}000000"><名前>テスト市{i}</名前></エリア>'
        for i in range(expected_units)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" ?><東京電力停電情報>'
        "<タイトル>テスト県</タイトル><停電軒数>0</停電軒数>"
        f"<更新日時>202612021900</更新日時>{areas}</東京電力停電情報>"
    )


# 🏘️ 東京電力の最小市区町村別 XML (地区1件)
def tepco_city_xml(households: int) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" ?><東京電力停電情報>'
        f"<タイトル>テスト市</タイトル><停電軒数>{households}</停電軒数>"
        "<更新日時>202612021900</更新日時>"
        f'<エリア コード="99999999999"><名前>テスト地区</名前>'
        f"<停電軒数>{households}</停電軒数></エリア></東京電力停電情報>"
    )


# 🏔️ 北陸電力の最小ページ (全市区町村 0件)
def hokuriku_page(pref_code: str, expected_units: int) -> str:
    rows = "".join(
        f'<tr  data-href="otj050_{pref_code}_{200 + i}.html">'
        f'<td class="marea">テスト市{i}</a></td>\n'
        '<td><div class="kosu"></div></td></tr>'
        for i in range(expected_units)
    )
    return f"<table>{rows}</table>"


# 🌸 東北電力の最小 JSON (全市区町村 0件)
def tohoku_json(pref_code: str, expected_units: int) -> str:
    details = [
        {"code": f"{pref_code}{100 + i}", "name": f"テスト市{i}", "count": 0}
        for i in range(expected_units)
    ]
    return json.dumps(
        {
            "pref_code": pref_code,
            "pref_name": "テスト県",
            "total": 0,
            "time": "2026年12月2日 18:35 現在",
            "details": details,
        },
        ensure_ascii=False,
    )


# 🗻 中部電力の最小ページ (全県停電なし)
def chuden_page() -> str:
    sections = "".join(
        f"<h3>{p.pref_name}</h3>"
        '<div class="noteiden"> 現在、広域にわたる停電は発生しておりません。 </div>'
        for p in CHUDEN_PREFECTURES
    )
    return f"市町村別停電戸数の記録（毎正時断面） 2026年12月2日18時00分 {sections}"


# 🌋 九州電力の最小 XML 群
def kyuden_list_xml(pref_code: str) -> str:
    pref = next(p for p in KYUDEN_PREFECTURES if p.pref_code == pref_code)
    regions = "".join(
        f"<REGION><REGION_ID>{rid}</REGION_ID><REGION_NAME>地方{rid}</REGION_NAME>"
        "<BLACKOUT_COUNT>0戸</BLACKOUT_COUNT></REGION>"
        for rid in pref.expected_cities_by_region
    )
    return (
        "<HEADER><RELEASE_DATE>20261202190000</RELEASE_DATE></HEADER>"
        f"<REGION_LIST>{regions}</REGION_LIST>"
    )


def kyuden_region_xml(pref_code: str, region_id: str) -> str:
    pref = next(p for p in KYUDEN_PREFECTURES if p.pref_code == pref_code)
    count = pref.expected_cities_by_region.get(region_id, 0)
    data = "".join(
        f"<DATA><CITY_ID>{i + 1}</CITY_ID><CITY_NAME>テスト市{i + 1}</CITY_NAME>"
        "<BLACKOUT_COUNT>0戸</BLACKOUT_COUNT></DATA>"
        for i in range(count)
    )
    return f"<DATA_LIST>{data}</DATA_LIST>"


# ⚡ 中国電力の最小ページ (停電なし)
def chugoku_zero_page(pref_name: str) -> str:
    return (
        f'<h4 class="p-main_title p-main_titleList">{pref_name}</h4>'
        "<p>最終更新日時：2026年12月03日 05:40</p>"
        '<p class="C u-mt-10 u-fz-09e">現在発生中の<br class="u-pc">停電はありません。</p>'
    )


# 🏘️ 中国電力の最小モーダル (地区1件)
def chugoku_modal() -> str:
    return (
        '<h3 class="c-modaldiv_title">停電発生状況</h3><table><tbody><tr>'
        '<td class="p-table-listValue01">テスト地区</td>'
        '<td class="R p-table-listValue02">約 10 戸</td>'
        "</tr></tbody></table>"
    )


# 🌐 URL で振り分ける既定スタブ (全事業者・全県 0 件)
def default_page(url: str) -> str:
    tepco = next((p for p in TEPCO_PREFECTURES if p.url == url), None)
    if tepco is not None:
        return tepco_pref_xml(tepco.pref_code, tepco.expected_units)
    if re.fullmatch(
        r"https://teideninfo\.tepco\.co\.jp/flash/xml/[0-9]{11}\.xml", url
    ):
        return tepco_city_xml(0)
    if url == "https://teiden-info.hepco.co.jp/municipality.html":
        return "<p>現在、停電は発生しておりません</p>"
    tohoku = next((p for p in TOHOKU_PREFECTURES if p.url == url), None)
    if tohoku is not None:
        return tohoku_json(tohoku.pref_code, tohoku.expected_units)
    if re.search(r"blackout/[0-9]{5}\.json$", url):
        return json.dumps({"details": []})
    hokuriku = next((p for p in HOKURIKU_PREFECTURES if p.url == url), None)
    if hokuriku is not None:
        return hokuriku_page(hokuriku.pref_code, hokuriku.expected_units)
    if "otj050_" in url:
        return (
            "<table><tr><th>町域名</th><th>発生日時</th>"
            "<th>停電戸数</th></tr></table>"
        )
    if url == "https://teiden.powergrid.chuden.co.jp/p/teiden_kosu/index.html":
        return chuden_page()
    if url.startswith("https://www.yonden.co.jp/"):
        return "<p>停電情報はありません</p>"
    kyuden_list = re.search(r"xml/c([0-9]{2})\.xml$", url)
    if kyuden_list:
        return kyuden_list_xml(kyuden_list.group(1))
    kyuden_region = re.search(r"xml/([0-9]{2})_([0-9]{2})\.xml$", url)
    if kyuden_region:
        return kyuden_region_xml(kyuden_region.group(1), kyuden_region.group(2))
    if url == "https://www.kansai-td.co.jp/interchange/teiden-info/ja/00.json":
        return "{}"
    if (
        url
        == "https://www.kansai-td.co.jp/interchange/teiden-info/ja/lastmodified-HP.json"
    ):
        return '{"datetime":"2026-12-02 19:28"}'
    chugoku = next((p for p in CHUGOKU_PREFECTURES if p.url == url), None)
    if chugoku is not None:
        return chugoku_zero_page(chugoku.pref_name)
    if re.fullmatch(
        r"https://www\.teideninfo\.energia\.co\.jp/LWC31050/index/[0-9]{5}", url
    ):
        return chugoku_modal()
    if url == "https://www.okidenmail.jp/bosai/api/xml_map_koazaBetsu.php":
        return fixture_text("outage-okiden-zero.xml")
    raise Exception(f"未対応の URL です: {url}")


def stub_fetch(overrides: dict | None = None):
    overrides = overrides or {}

    def fetch(url: str, headers: dict | None = None) -> str:
        if url in overrides:
            value = overrides[url]
            if isinstance(value, Exception):
                raise value
            return value
        return default_page(url)

    return fetch


# 📦 全スコープ数: 東京電力9 + 北海道1 + 東北7 + 北陸4 + 中部5 +
# 四国4 + 九州7 + 関西9 + 中国5 + 沖縄1 = 52
ALL_SCOPES = 52

KANSAI_BASE = "https://www.kansai-td.co.jp/interchange/teiden-info/ja/"
OKIDEN_API_URL = "https://www.okidenmail.jp/bosai/api/xml_map_koazaBetsu.php"
CHUGOKU_YAMAGUCHI_URL = "https://www.teideninfo.energia.co.jp/LWC31235.html"
CHUGOKU_SHUNAN_MODAL_URL = (
    "https://www.teideninfo.energia.co.jp/LWC31050/index/35215"
)


class PowerOutageSourceTest(unittest.TestCase):
    def test_全県0件なら下書きなし全スコープ取得済み失敗なし(self):
        snapshots = fetch_power_outage_snapshots(stub_fetch())
        self.assertEqual(snapshots.drafts, [])
        self.assertEqual(snapshots.failures, [])
        self.assertEqual(len(snapshots.fetched_scopes), ALL_SCOPES)
        self.assertIn("tepco-pg:13", snapshots.fetched_scopes)
        self.assertIn("chuden-pg:21", snapshots.fetched_scopes)
        self.assertIn("kyuden-td:46", snapshots.fetched_scopes)

    def test_東京電力は実xmlから下書きになり地区詳細と認証cookieが付く(self):
        chiba = next(p for p in TEPCO_PREFECTURES if p.pref_code == "12")
        futtsu_city_url = (
            "https://teideninfo.tepco.co.jp/flash/xml/12226000000.xml"
        )
        seen_headers: dict[str, dict | None] = {}

        def fetch(url: str, headers: dict | None = None) -> str:
            seen_headers[url] = headers
            if url == chiba.url:
                return fixture_text("outage-tepco-chiba-nonzero.xml")
            if url == futtsu_city_url:
                return fixture_text("outage-tepco-futtsu-nonzero.xml")
            return default_page(url)

        snapshots = fetch_power_outage_snapshots(fetch)
        self.assertEqual(snapshots.failures, [])
        self.assertEqual(len(snapshots.drafts), 1)
        draft = snapshots.drafts[0]
        self.assertEqual(draft.key, "power-outage:tepco-pg:12")
        self.assertEqual(draft.utility_name, "東京電力パワーグリッド")
        self.assertEqual(draft.status, "ongoing")
        self.assertEqual(draft.total_households, 20)
        self.assertEqual(draft.total_households_label, "約20戸")
        # 📌 市区町村側の生成ラベルも「戸」で、合計と単位がそろう (監査 F9)
        self.assertEqual(draft.municipalities[0].households_label, "約20戸")
        self.assertEqual(draft.reported_at, "2026-12-02T22:44:00+09:00")
        self.assertEqual(
            draft.source_url,
            "https://teideninfo.tepco.co.jp/html/12000000000.html",
        )
        self.assertEqual(len(draft.municipalities), 1)
        self.assertEqual(draft.municipalities[0].name, "富津市")
        self.assertEqual(
            [(d.name, d.households) for d in draft.municipalities[0].districts or []],
            [("金谷", 20)],
        )
        # 🍪 認証 Cookie は東京電力の県別・市区町村別 XML にだけ付く
        self.assertEqual(
            (seen_headers.get(chiba.url) or {}).get("Cookie"),
            "teideninfo-auth=sk3PT518",
        )
        self.assertEqual(
            (seen_headers.get(futtsu_city_url) or {}).get("Cookie"),
            "teideninfo-auth=sk3PT518",
        )
        self.assertIsNone(seen_headers.get(TOHOKU_PREFECTURES[0].url))

    def test_東京電力の市区町村数が基準から外れたらその県だけ見送る(self):
        chiba = next(p for p in TEPCO_PREFECTURES if p.pref_code == "12")
        snapshots = fetch_power_outage_snapshots(
            stub_fetch({chiba.url: tepco_pref_xml("12", 5)})
        )
        self.assertNotIn("tepco-pg:12", snapshots.fetched_scopes)
        self.assertEqual(
            [f.scope for f in snapshots.failures], ["tepco-pg:12"]
        )
        self.assertEqual(len(snapshots.fetched_scopes), ALL_SCOPES - 1)

    def test_取得失敗はそのスコープだけが外れる(self):
        gunma = next(p for p in TEPCO_PREFECTURES if p.pref_code == "10")
        snapshots = fetch_power_outage_snapshots(
            stub_fetch({gunma.url: Exception("network down")})
        )
        self.assertEqual(len(snapshots.fetched_scopes), ALL_SCOPES - 1)
        self.assertNotIn("tepco-pg:10", snapshots.fetched_scopes)
        self.assertEqual(
            [f.scope for f in snapshots.failures], ["tepco-pg:10"]
        )
        self.assertIn("network down", snapshots.failures[0].message)

    def test_解釈健全性の失敗もスコープ単位で隔離される(self):
        toyama = next(p for p in HOKURIKU_PREFECTURES if p.pref_code == "16")
        snapshots = fetch_power_outage_snapshots(
            stub_fetch({toyama.url: hokuriku_page("16", 3)})
        )
        self.assertNotIn("hokuriku-td:16", snapshots.fetched_scopes)
        self.assertEqual(
            [f.scope for f in snapshots.failures], ["hokuriku-td:16"]
        )
        self.assertEqual(
            len([d for d in snapshots.drafts if d.utility_id == "hokuriku-td"]),
            0,
        )

    def test_北陸は停電中の市区町村の地区詳細が付く(self):
        toyama = next(p for p in HOKURIKU_PREFECTURES if p.pref_code == "16")
        page = hokuriku_page("16", toyama.expected_units).replace(
            '<tr  data-href="otj050_16_200.html"><td class="marea">テスト市0</a></td>\n<td><div class="kosu"></div></td></tr>',
            '<tr  data-href="otj050_16_201.html"><td class="marea">富山市</a></td>\n<td><div class="kosu">約500戸</div></td></tr>',
            1,
        )
        district_url = (
            "https://www.rikuden.co.jp/nw/teiden/f1/now/otj050_16_201.html"
        )
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {
                    toyama.url: page,
                    district_url: fixture_text(
                        "outage-hokuriku-district-nonzero.html"
                    ),
                }
            )
        )
        draft = next(
            d for d in snapshots.drafts if d.key == "power-outage:hokuriku-td:16"
        )
        self.assertEqual(draft.total_households, 500)
        city = next(m for m in draft.municipalities if m.name == "富山市")
        self.assertEqual(
            [(d.name, d.households) for d in city.districts or []],
            [("呉羽町", 300), ("五福", 200)],
        )

    def test_東北は停電中の市区町村の地区詳細jsonが付く(self):
        miyagi = next(p for p in TOHOKU_PREFECTURES if p.pref_code == "04")
        data = json.loads(tohoku_json("04", miyagi.expected_units))
        data["details"][0] = {
            "code": "04101",
            "name": "仙台市青葉区",
            "count": 120,
        }
        data["total"] = 120
        city_url = "https://nw.tohoku-epco.co.jp/teideninfo/blackout/04101.json"
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {
                    miyagi.url: json.dumps(data, ensure_ascii=False),
                    city_url: json.dumps(
                        {
                            "city_name": "仙台市青葉区",
                            "details": [{"name": "テスト地区", "count": 50}],
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        )
        draft = next(
            d for d in snapshots.drafts if d.key == "power-outage:tohoku-nw:04"
        )
        self.assertEqual(draft.total_households, 120)
        aoba = next(m for m in draft.municipalities if m.name == "仙台市青葉区")
        self.assertEqual(
            [d.to_dict() for d in aoba.districts or []],
            [
                {
                    "name": "テスト地区",
                    "households": 50,
                    "householdsLabel": "約50戸",
                    "lessThan": False,
                }
            ],
        )

    def test_関西は全域ファイルが空なら全県停電なしで取得済みになる(self):
        snapshots = fetch_power_outage_snapshots(stub_fetch())
        for pref in KANSAI_PREFECTURES:
            self.assertIn(
                f"kansai-td:{pref.pref_code}", snapshots.fetched_scopes
            )
        self.assertEqual(
            len([d for d in snapshots.drafts if d.utility_id == "kansai-td"]),
            0,
        )

    def test_関西は停電のある県だけ県別jsonを読み政令市は区が付く(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {
                    f"{KANSAI_BASE}00.json": fixture_text(
                        "outage-kansai-00-nonzero.json"
                    ),
                    f"{KANSAI_BASE}27.json": fixture_text(
                        "outage-kansai-27-nonzero.json"
                    ),
                    f"{KANSAI_BASE}27100.json": fixture_text(
                        "outage-kansai-27100-nonzero.json"
                    ),
                }
            )
        )
        self.assertEqual(snapshots.failures, [])
        draft = next(
            d for d in snapshots.drafts if d.key == "power-outage:kansai-td:27"
        )
        self.assertEqual(draft.utility_name, "関西電力送配電")
        self.assertEqual(draft.total_households, 330)
        self.assertEqual(draft.reported_at, "2026-12-02T19:28:00+09:00")
        osaka = next(m for m in draft.municipalities if m.name == "大阪市")
        self.assertEqual(
            [(d.name, d.households) for d in osaka.districts or []],
            [("北区", 120), ("中央区", 90)],
        )
        self.assertEqual(
            len([d for d in snapshots.drafts if d.utility_id == "kansai-td"]),
            1,
        )

    def test_関西の全域ファイルが読めなければ全県が見送られる(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch({f"{KANSAI_BASE}00.json": Exception("network down")})
        )
        self.assertEqual(
            len(
                [
                    s
                    for s in snapshots.fetched_scopes
                    if s.startswith("kansai-td:")
                ]
            ),
            0,
        )
        self.assertEqual(
            len(
                [
                    f
                    for f in snapshots.failures
                    if f.scope.startswith("kansai-td:")
                ]
            ),
            len(KANSAI_PREFECTURES),
        )
        self.assertEqual(
            len(snapshots.fetched_scopes),
            ALL_SCOPES - len(KANSAI_PREFECTURES),
        )

    def test_沖縄は停電なしの実xmlで取得済み下書きなしになる(self):
        snapshots = fetch_power_outage_snapshots(stub_fetch())
        self.assertIn("okiden:47", snapshots.fetched_scopes)
        self.assertEqual(
            len([d for d in snapshots.drafts if d.utility_id == "okiden"]),
            0,
        )

    def test_沖縄は停電中のxmlから下書きが作られる(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {OKIDEN_API_URL: fixture_text("outage-okiden-nonzero.xml")}
            )
        )
        draft = next(
            d for d in snapshots.drafts if d.key == "power-outage:okiden:47"
        )
        self.assertEqual(draft.utility_name, "沖縄電力")
        self.assertEqual(draft.pref_name, "沖縄県")
        self.assertEqual(draft.total_households, 150)
        self.assertEqual(draft.reported_at, "2026-12-02T19:00:00+09:00")
        self.assertEqual(
            [m.name for m in draft.municipalities], ["那覇市", "浦添市"]
        )

    def test_沖縄の取得失敗はそのスコープだけが外れる(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch({OKIDEN_API_URL: Exception("network down")})
        )
        self.assertNotIn("okiden:47", snapshots.fetched_scopes)
        self.assertEqual([f.scope for f in snapshots.failures], ["okiden:47"])
        self.assertEqual(len(snapshots.fetched_scopes), ALL_SCOPES - 1)

    def test_中国は実ページから下書きになりモーダルの地区詳細が付く(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {
                    CHUGOKU_YAMAGUCHI_URL: fixture_text(
                        "outage-chugoku-35-nonzero.html"
                    ),
                    CHUGOKU_SHUNAN_MODAL_URL: fixture_text(
                        "outage-chugoku-35215-modal-nonzero.html"
                    ),
                }
            )
        )
        self.assertEqual(snapshots.failures, [])
        draft = next(
            d for d in snapshots.drafts if d.key == "power-outage:chugoku-nw:35"
        )
        self.assertEqual(draft.utility_name, "中国電力ネットワーク")
        self.assertEqual(draft.pref_name, "山口県")
        self.assertEqual(draft.status, "ongoing")
        self.assertEqual(draft.total_households, 170)
        # 📌 合計の表示ラベルは _to_draft が全事業者で「戸」に統一する
        # (市区町村側のラベルも出典の単位「戸」で、合計と単位がそろう。監査 F9)
        self.assertEqual(draft.total_households_label, "約170戸")
        self.assertEqual(draft.municipalities[0].households_label, "約170戸")
        self.assertEqual(draft.reported_at, "2026-12-03T05:35:00+09:00")
        self.assertEqual(draft.source_url, CHUGOKU_YAMAGUCHI_URL)
        self.assertEqual(len(draft.municipalities), 1)
        self.assertEqual(draft.municipalities[0].name, "周南市")
        self.assertEqual(
            [(d.name, d.households) for d in draft.municipalities[0].districts or []],
            [
                ("大字大道理", 10),
                ("大字大道理字大久保", 10),
                ("大字大道理字田代上", 10),
                ("大字大道理字田代下", 10),
                ("大字大向", 40),
                ("大字大向字石の原", 20),
                ("大字大向字二俣下", 10),
                ("大字鹿野上上渋川", 10),
                ("大字鹿野下", 30),
                ("大字鹿野下大泉", 10),
                ("大字鹿野下小泉", 20),
                ("大字鹿野下垂門", 30),
                ("大字鹿野下細野", 10),
            ],
        )

    def test_中国は全県停電なしなら下書きなし全スコープ取得済みになる(self):
        snapshots = fetch_power_outage_snapshots(stub_fetch())
        for pref in CHUGOKU_PREFECTURES:
            self.assertIn(
                f"chugoku-nw:{pref.pref_code}", snapshots.fetched_scopes
            )
        self.assertEqual(
            len([d for d in snapshots.drafts if d.utility_id == "chugoku-nw"]),
            0,
        )

    def test_中国はモーダルの取得失敗でも県の下書きは地区なしで作られる(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {
                    CHUGOKU_YAMAGUCHI_URL: fixture_text(
                        "outage-chugoku-35-nonzero.html"
                    ),
                    CHUGOKU_SHUNAN_MODAL_URL: Exception("network down"),
                }
            )
        )
        self.assertIn("chugoku-nw:35", snapshots.fetched_scopes)
        self.assertEqual(snapshots.failures, [])
        draft = next(
            d for d in snapshots.drafts if d.key == "power-outage:chugoku-nw:35"
        )
        self.assertEqual(draft.total_households, 170)
        self.assertIsNone(draft.municipalities[0].districts)

    def test_中国の県ページが壊れていればその県だけ見送られる(self):
        snapshots = fetch_power_outage_snapshots(
            stub_fetch(
                {CHUGOKU_YAMAGUCHI_URL: "<html><body>404</body></html>"}
            )
        )
        self.assertNotIn("chugoku-nw:35", snapshots.fetched_scopes)
        self.assertEqual(
            [f.scope for f in snapshots.failures], ["chugoku-nw:35"]
        )
        self.assertEqual(len(snapshots.fetched_scopes), ALL_SCOPES - 1)


if __name__ == "__main__":
    unittest.main()
