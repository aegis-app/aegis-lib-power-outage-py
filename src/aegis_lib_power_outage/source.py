"""停電情報 (電力会社の公開ページ) の取り込み (Python 版)。

Node 版 aegis-lib-power-outage の source.ts の移植。一般送配電
事業者の停電情報ページを巡回し、県単位の下書きを作る
(判断記録 27)。変換は convert が担い、本モジュールは巡回と
下書き化だけを行う。

📌 作法は有効集合型 (避難情報と同じ):
- 事業者×都道府県をスコープとし、健全に取得できたスコープだけを
  fetched_scopes に入れる
- 取得・解釈に失敗したスコープは fetched_scopes から外し、
  呼び出し側が前回状態を保持する (障害を「全復旧」と誤読しない)
- 県内で停電中の市区町村が1つでもあれば下書きを作り、無ければ
  下書きなし (呼び出し側が復旧イベントを1回だけ配信して閉じる)
📌 地区別の詳細 (北陸の地区ページ・東北の市区町村別 JSON・
東京電力の市区町村別 XML・中国のモーダル) は停電中の市区町村に
ついてだけ追加で取得する。詳細の取得失敗は県の健全性を損なわない
(地区なしで下書きを作る)。
📌 Node 版は全スコープを直列に巡回するため、下書き・スコープ・
失敗の並び順は Node 版と同一になる。

⚠️ Node 版との表現差: 既定の取得は aegis-lib-core (Python 版)
の fetch_text (User-Agent + 15秒) を使う。Node 版の既定取得に
ある 403 時の curl フォールバックと送信プロキシ
(A2S_OUTAGE_PROXY_URL) は Python 版 core 未移植のため含まない
(SPLIT-PLAN §7。必要なら取得関数を差し替えること)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from aegis_lib_core import fetch_text as _core_fetch_text
from aegis_lib_core import log_warn

from .convert import (
    CHUDEN_PREFECTURES,
    KANSAI_WARD_CITY_CODES,
    format_household_label,
    kansai_tree_to_parsed,
    parse_chuden_page,
    parse_chugoku_modal_page,
    parse_chugoku_pref_page,
    parse_hepco_page,
    parse_hokuriku_district_page,
    parse_hokuriku_page,
    parse_kansai_last_modified,
    parse_kansai_tree,
    parse_kyuden_region_list_xml,
    parse_kyuden_region_xml,
    parse_kyuden_release_date,
    parse_okiden_map_xml,
    parse_tepco_city_xml,
    parse_tepco_pref_xml,
    parse_tohoku_city_json,
    parse_tohoku_pref_json,
    parse_yonden_page,
    sum_known,
)
from .types import (
    ParsedPrefectureOutage,
    PowerOutageDraft,
    PowerOutageMunicipality,
    PowerOutageUtilityId,
)

# 🌐 取得関数の形 (URL と任意の追加ヘッダを受けて本文を返す)
FetchText = Callable[[str, dict[str, str] | None], str]


def _fetch_text_default(url: str, headers: dict[str, str] | None = None) -> str:
    """共有基盤 (aegis-lib-core) の fetch_text を使う。"""
    return _core_fetch_text(url, label="停電情報ページ", headers=headers)


def _describe_error(err: BaseException) -> str:
    """エラーを原因チェーン (__cause__) まで1行に展開する
    (Node 版 core の describeError 相当)。
    """
    parts: list[str] = []
    cur: BaseException | None = err
    for _ in range(4):
        if cur is None:
            break
        s = str(cur) or type(cur).__name__
        if parts and type(cur).__name__ not in ("Exception",) and not s.startswith(
            type(cur).__name__
        ):
            s = f"{type(cur).__name__}: {s}"
        parts.append(s)
        cur = cur.__cause__
    return " ← ".join(parts)


@dataclass
class PowerOutageFailure:
    """スコープ単位の失敗 (呼び出し側はこのスコープの前回状態を保持する)。"""

    scope: str
    message: str

    def to_dict(self) -> dict:
        return {"scope": self.scope, "message": self.message}


@dataclass
class PowerOutageSnapshots:
    drafts: list[PowerOutageDraft] = field(default_factory=list)
    fetched_scopes: list[str] = field(default_factory=list)
    failures: list[PowerOutageFailure] = field(default_factory=list)


# 🏢 事業者の表示名
POWER_OUTAGE_UTILITY_NAMES: dict[str, str] = {
    "tepco-pg": "東京電力パワーグリッド",
    "hepco-nw": "北海道電力ネットワーク",
    "tohoku-nw": "東北電力ネットワーク",
    "hokuriku-td": "北陸電力送配電",
    "chuden-pg": "中部電力パワーグリッド",
    "yonden-td": "四国電力送配電",
    "kyuden-td": "九州電力送配電",
    "kansai-td": "関西電力送配電",
    "chugoku-nw": "中国電力ネットワーク",
    "okiden": "沖縄電力",
}


@dataclass(frozen=True)
class HtmlPrefectureConfig:
    """静的ページ型の県別設定 (expected_units は解釈健全性の基準件数)。"""

    pref_code: str
    pref_name: str
    url: str
    expected_units: int


# 🗼 東京電力パワーグリッド (地域別 XML、約10分間隔で更新)。
# 人間向け HTML の表は仮置きで実値を持たないため、ページの JS が
# 読む flash/xml/ の地域別 XML を直接読む (判断記録 30)。
TEPCO_PREFECTURES: tuple[HtmlPrefectureConfig, ...] = (
    HtmlPrefectureConfig("08", "茨城県", "https://teideninfo.tepco.co.jp/flash/xml/08000000000.xml", 44),
    HtmlPrefectureConfig("09", "栃木県", "https://teideninfo.tepco.co.jp/flash/xml/09000000000.xml", 25),
    HtmlPrefectureConfig("10", "群馬県", "https://teideninfo.tepco.co.jp/flash/xml/10000000000.xml", 35),
    HtmlPrefectureConfig("11", "埼玉県", "https://teideninfo.tepco.co.jp/flash/xml/11000000000.xml", 72),
    HtmlPrefectureConfig("12", "千葉県", "https://teideninfo.tepco.co.jp/flash/xml/12000000000.xml", 59),
    HtmlPrefectureConfig("13", "東京都", "https://teideninfo.tepco.co.jp/flash/xml/13000000000.xml", 53),
    HtmlPrefectureConfig("14", "神奈川県", "https://teideninfo.tepco.co.jp/flash/xml/14000000000.xml", 58),
    HtmlPrefectureConfig("19", "山梨県", "https://teideninfo.tepco.co.jp/flash/xml/19000000000.xml", 27),
    # 📌 静岡県は富士川以東のみ東京電力パワーグリッドのエリア
    HtmlPrefectureConfig("22", "静岡県", "https://teideninfo.tepco.co.jp/flash/xml/22000000000.xml", 20),
)

TEPCO_XML_BASE = "https://teideninfo.tepco.co.jp/flash/xml/"
# 🍪 地域別 XML の取得に要る Cookie。サイト自身の JS が全訪問者へ
# 公開する固定値で、秘密情報ではない (判断記録 30)
TEPCO_AUTH_HEADERS: dict[str, str] = {"Cookie": "teideninfo-auth=sk3PT518"}


def _tepco_page_url(pref_code: str) -> str:
    """利用者向けの県別ページ (下書きの出典 URL)。"""
    return f"https://teideninfo.tepco.co.jp/html/{pref_code}000000000.html"


# 🏔️ 北陸電力送配電 (県別ページ、約10分間隔で更新)
HOKURIKU_PREFECTURES: tuple[HtmlPrefectureConfig, ...] = (
    HtmlPrefectureConfig("16", "富山県", "https://www.rikuden.co.jp/nw/teiden/f1/now/otj040_16.html", 15),
    HtmlPrefectureConfig("17", "石川県", "https://www.rikuden.co.jp/nw/teiden/f1/now/otj040_17.html", 19),
    HtmlPrefectureConfig("18", "福井県", "https://www.rikuden.co.jp/nw/teiden/f1/now/otj040_18.html", 12),
    # 📌 岐阜県は飛騨市・郡上市のみ北陸電力送配電のエリア
    HtmlPrefectureConfig("21", "岐阜県", "https://www.rikuden.co.jp/nw/teiden/f1/now/otj040_21.html", 2),
)

HOKURIKU_BASE = "https://www.rikuden.co.jp/nw/teiden/f1/now/"

# 🌊 四国電力送配電 (県別ページ)
YONDEN_PREFECTURES: tuple[HtmlPrefectureConfig, ...] = (
    HtmlPrefectureConfig("36", "徳島県", "https://www.yonden.co.jp/nw/teiden-info/tokushima.html", 0),
    HtmlPrefectureConfig("37", "香川県", "https://www.yonden.co.jp/nw/teiden-info/kagawa.html", 0),
    HtmlPrefectureConfig("38", "愛媛県", "https://www.yonden.co.jp/nw/teiden-info/ehime.html", 0),
    HtmlPrefectureConfig("39", "高知県", "https://www.yonden.co.jp/nw/teiden-info/kochi.html", 0),
)

# 🌸 東北電力ネットワーク (県別 JSON、約10分間隔で更新)
TOHOKU_PREFECTURES: tuple[HtmlPrefectureConfig, ...] = (
    HtmlPrefectureConfig("02", "青森県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/02.json", 40),
    HtmlPrefectureConfig("03", "岩手県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/03.json", 33),
    HtmlPrefectureConfig("04", "宮城県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/04.json", 39),
    HtmlPrefectureConfig("05", "秋田県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/05.json", 25),
    HtmlPrefectureConfig("06", "山形県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/06.json", 35),
    HtmlPrefectureConfig("07", "福島県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/07.json", 59),
    HtmlPrefectureConfig("15", "新潟県", "https://nw.tohoku-epco.co.jp/teideninfo/blackout/15.json", 37),
)

TOHOKU_BASE = "https://nw.tohoku-epco.co.jp/teideninfo/blackout/"


@dataclass(frozen=True)
class KyudenPrefectureConfig:
    pref_code: str
    pref_name: str
    expected_cities_by_region: dict[str, int]


# 🌋 九州電力送配電 (県別 XML。地方ごとの市区町村数は解釈健全性の
# 基準。地方一覧自体は巡回ごとに c<県>.xml から取り直す)
KYUDEN_PREFECTURES: tuple[KyudenPrefectureConfig, ...] = (
    KyudenPrefectureConfig("40", "福岡県", {"01": 23, "02": 15, "03": 19, "04": 15}),
    KyudenPrefectureConfig("41", "佐賀県", {"01": 4, "02": 16}),
    KyudenPrefectureConfig("42", "長崎県", {"01": 2, "02": 3, "03": 7, "04": 9}),
    KyudenPrefectureConfig("43", "熊本県", {"01": 27, "02": 6, "03": 6, "04": 10}),
    KyudenPrefectureConfig("44", "大分県", {"01": 5, "02": 5, "03": 5, "04": 3}),
    KyudenPrefectureConfig("45", "宮崎県", {"01": 5, "02": 9, "03": 5, "04": 7}),
    KyudenPrefectureConfig("46", "鹿児島県", {"01": 13, "02": 16, "03": 9, "04": 5}),
)

KYUDEN_BASE = "https://www.kyuden.co.jp/td_teiden/xml/"


@dataclass(frozen=True)
class PrefectureName:
    pref_code: str
    pref_name: str


# 🐙 関西電力送配電 (静的 JSON 群。県の有無は全域ファイル
# 00.json が決めるため、市区町村数の基準は置かず、木の構造
# 検証が解釈健全性になる)
KANSAI_PREFECTURES: tuple[PrefectureName, ...] = (
    PrefectureName("27", "大阪府"),
    PrefectureName("26", "京都府"),
    PrefectureName("28", "兵庫県"),
    PrefectureName("29", "奈良県"),
    PrefectureName("30", "和歌山県"),
    PrefectureName("25", "滋賀県"),
    PrefectureName("18", "福井県"),
    PrefectureName("21", "岐阜県"),
    PrefectureName("24", "三重県"),
)

KANSAI_BASE = "https://www.kansai-td.co.jp/interchange/teiden-info/ja/"
KANSAI_INFO_URL = "https://www.kansai-td.co.jp/teiden-info/"

# ⚡ 中国電力ネットワーク (県別ページ。停電中の市区町村は
# モーダルの地区詳細も取る。判断記録 34)
CHUGOKU_PREFECTURES: tuple[HtmlPrefectureConfig, ...] = (
    HtmlPrefectureConfig("31", "鳥取県", "https://www.teideninfo.energia.co.jp/LWC31231.html", 0),
    HtmlPrefectureConfig("32", "島根県", "https://www.teideninfo.energia.co.jp/LWC31232.html", 0),
    HtmlPrefectureConfig("33", "岡山県", "https://www.teideninfo.energia.co.jp/LWC31233.html", 0),
    HtmlPrefectureConfig("34", "広島県", "https://www.teideninfo.energia.co.jp/LWC31234.html", 0),
    HtmlPrefectureConfig("35", "山口県", "https://www.teideninfo.energia.co.jp/LWC31235.html", 0),
)

CHUGOKU_MODAL_BASE = "https://www.teideninfo.energia.co.jp/LWC31050/index/"

# 🌺 沖縄電力 (静的 XML API。県は沖縄県のみ)
OKIDEN_API_URL = "https://www.okidenmail.jp/bosai/api/xml_map_koazaBetsu.php"
OKIDEN_INFO_URL = "https://www.okidenmail.jp/bosai/info/index.html"

# 🏔️ 北海道電力ネットワーク (全道1ページ)
HEPCO_URL = "https://teiden-info.hepco.co.jp/municipality.html"

# 🗻 中部電力パワーグリッド (戸数速報ページ。5県分が1ページ)
CHUDEN_URL = "https://teiden.powergrid.chuden.co.jp/p/teiden_kosu/index.html"


def _scope_of(utility_id: str, pref_code: str) -> str:
    """スコープ文字列 (ストアの有効集合の単位)。"""
    return f"{utility_id}:{pref_code}"


def _to_draft(
    utility_id: PowerOutageUtilityId,
    pref_code: str,
    pref_name: str,
    parsed: ParsedPrefectureOutage,
    source_url: str,
) -> PowerOutageDraft | None:
    """パース結果から下書きを作る。停電中の市区町村が無ければ None
    (スコープは取得済みとして扱い、呼び出し側が復旧として閉じる)。
    """
    municipalities = [
        PowerOutageMunicipality(
            name=m.name,
            households=m.households,
            households_label=m.households_label,
            less_than=m.less_than,
            districts=m.districts,
        )
        for m in parsed.municipalities
        if m.households is None or m.households > 0
    ]
    if not municipalities:
        return None
    total = parsed.total_households
    return PowerOutageDraft(
        kind="power-outage",
        key=f"power-outage:{utility_id}:{pref_code}",
        utility_id=utility_id,
        utility_name=POWER_OUTAGE_UTILITY_NAMES[utility_id],
        pref_code=pref_code,
        pref_name=pref_name,
        status="ongoing",
        municipalities=municipalities,
        total_households=total,
        total_households_label=(
            format_household_label(total, False, "軒", True)
            if total is not None and total > 0
            else ""
        ),
        reported_at=parsed.reported_at,
        time=parsed.reported_at or "",
        source_url=source_url,
    )


def fetch_power_outage_snapshots(
    fetch_text: FetchText | None = None,
) -> PowerOutageSnapshots:
    """全事業者を巡回して県単位のスナップショットを集める。"""
    fetch = fetch_text if fetch_text is not None else _fetch_text_default
    drafts: list[PowerOutageDraft] = []
    fetched_scopes: list[str] = []
    failures: list[PowerOutageFailure] = []

    # 🧩 スコープ1件分の処理 (失敗は failures へ回し、スコープを
    # 取得済みにしない)
    def run(
        utility_id: PowerOutageUtilityId,
        pref_code: str,
        job: Callable[[], PowerOutageDraft | None],
    ) -> None:
        scope = _scope_of(utility_id, pref_code)
        try:
            draft = job()
            fetched_scopes.append(scope)
            if draft is not None:
                drafts.append(draft)
        except Exception as error:  # noqa: BLE001 (Node 版も全例外を回収する)
            failures.append(
                PowerOutageFailure(scope=scope, message=_describe_error(error))
            )

    # 🗼 東京電力パワーグリッド (県別 XML → 停電中の市区町村は
    # 市区町村別 XML で地区詳細も取る。二段構え)
    for pref in TEPCO_PREFECTURES:

        def tepco_job(pref=pref):
            parsed = parse_tepco_pref_xml(
                fetch(pref.url, TEPCO_AUTH_HEADERS), pref.expected_units
            )
            if not parsed.ok or parsed.value is None:
                raise ValueError(parsed.reason)
            value = parsed.value
            for muni in value.municipalities:
                if (muni.households or 0) <= 0 or not muni.detail_ref:
                    continue
                try:
                    detail = parse_tepco_city_xml(
                        fetch(
                            f"{TEPCO_XML_BASE}{muni.detail_ref}.xml",
                            TEPCO_AUTH_HEADERS,
                        )
                    )
                    if detail.ok and detail.value:
                        muni.districts = [
                            d
                            for d in detail.value
                            if d.households is None or d.households > 0
                        ]
                except Exception as error:  # noqa: BLE001
                    log_warn(
                        f"東京電力パワーグリッド {pref.pref_name}{muni.name} "
                        f"の地区詳細を取得できませんでした: {_describe_error(error)}",
                        "power-outage",
                    )
            return _to_draft(
                "tepco-pg", pref.pref_code, pref.pref_name,
                value, _tepco_page_url(pref.pref_code),
            )

        run("tepco-pg", pref.pref_code, tepco_job)

    # 🏔️ 北海道電力ネットワーク
    def hepco_job():
        parsed = parse_hepco_page(fetch(HEPCO_URL))
        if not parsed.ok or parsed.value is None:
            raise ValueError(parsed.reason)
        return _to_draft("hepco-nw", "01", "北海道", parsed.value, HEPCO_URL)

    run("hepco-nw", "01", hepco_job)

    # 🌸 東北電力ネットワーク (停電中の市区町村は地区詳細も取る)
    for pref in TOHOKU_PREFECTURES:

        def tohoku_job(pref=pref):
            parsed = parse_tohoku_pref_json(
                fetch(pref.url), pref.pref_code, pref.expected_units
            )
            if not parsed.ok or parsed.value is None:
                raise ValueError(parsed.reason)
            value = parsed.value
            for muni in value.municipalities:
                if (muni.households or 0) <= 0 or not muni.detail_ref:
                    continue
                try:
                    detail = parse_tohoku_city_json(
                        fetch(f"{TOHOKU_BASE}{muni.detail_ref}.json")
                    )
                    if detail.ok and detail.value:
                        muni.districts = detail.value
                except Exception as error:  # noqa: BLE001
                    log_warn(
                        f"東北電力ネットワーク {pref.pref_name}{muni.name} "
                        f"の地区詳細を取得できませんでした: {_describe_error(error)}",
                        "power-outage",
                    )
            return _to_draft(
                "tohoku-nw", pref.pref_code, pref.pref_name,
                value, "https://nw.tohoku-epco.co.jp/teideninfo/",
            )

        run("tohoku-nw", pref.pref_code, tohoku_job)

    # 🏔️ 北陸電力送配電 (停電中の市区町村は地区詳細ページも取る)
    for pref in HOKURIKU_PREFECTURES:

        def hokuriku_job(pref=pref):
            parsed = parse_hokuriku_page(
                fetch(pref.url), pref.expected_units
            )
            if not parsed.ok or parsed.value is None:
                raise ValueError(parsed.reason)
            value = parsed.value
            for muni in value.municipalities:
                if (muni.households or 0) <= 0 or not muni.detail_ref:
                    continue
                try:
                    detail = parse_hokuriku_district_page(
                        fetch(f"{HOKURIKU_BASE}{muni.detail_ref}")
                    )
                    if detail.ok and detail.value:
                        muni.districts = [
                            d
                            for d in detail.value
                            if d.households is None or d.households > 0
                        ]
                except Exception as error:  # noqa: BLE001
                    log_warn(
                        f"北陸電力送配電 {pref.pref_name}{muni.name} "
                        f"の地区詳細を取得できませんでした: {_describe_error(error)}",
                        "power-outage",
                    )
            return _to_draft(
                "hokuriku-td", pref.pref_code, pref.pref_name, value, pref.url
            )

        run("hokuriku-td", pref.pref_code, hokuriku_job)

    # 🗻 中部電力パワーグリッド (1ページで5県分。ページ全体の
    # 取得・解釈に失敗したら5県とも取得済みにしない)
    chuden: dict[str, ParsedPrefectureOutage] | None = None
    chuden_error: str | None = None
    try:
        parsed_chuden = parse_chuden_page(fetch(CHUDEN_URL))
        if not parsed_chuden.ok or parsed_chuden.value is None:
            raise ValueError(parsed_chuden.reason)
        chuden = parsed_chuden.value
    except Exception as error:  # noqa: BLE001
        chuden_error = _describe_error(error)
    for pref in CHUDEN_PREFECTURES:
        scope = _scope_of("chuden-pg", pref.pref_code)
        value = chuden.get(pref.pref_code) if chuden is not None else None
        if value is None:
            failures.append(
                PowerOutageFailure(
                    scope=scope,
                    message=chuden_error or f"{pref.pref_name} のセクションがありません",
                )
            )
            continue
        fetched_scopes.append(scope)
        draft = _to_draft(
            "chuden-pg", pref.pref_code, pref.pref_name, value, CHUDEN_URL
        )
        if draft is not None:
            drafts.append(draft)

    # 🌊 四国電力送配電
    for pref in YONDEN_PREFECTURES:

        def yonden_job(pref=pref):
            parsed = parse_yonden_page(fetch(pref.url))
            if not parsed.ok or parsed.value is None:
                raise ValueError(parsed.reason)
            return _to_draft(
                "yonden-td", pref.pref_code, pref.pref_name, parsed.value, pref.url
            )

        run("yonden-td", pref.pref_code, yonden_job)

    # 🌋 九州電力送配電 (県別 XML → 地方別 XML。地方が1つでも
    # 取れなければ県全体を見送る: 部分的な合計を完全な値として
    # 出さないため)
    for pref in KYUDEN_PREFECTURES:

        def kyuden_job(pref=pref):
            list_xml = fetch(f"{KYUDEN_BASE}c{pref.pref_code}.xml")
            regions = parse_kyuden_region_list_xml(list_xml)
            if not regions.ok or regions.value is None:
                raise ValueError(regions.reason)
            municipalities = []
            for region in regions.value:
                expected = pref.expected_cities_by_region.get(region["id"])
                xml = fetch(f"{KYUDEN_BASE}{pref.pref_code}_{region['id']}.xml")
                parsed = parse_kyuden_region_xml(xml, expected)
                if not parsed.ok or parsed.value is None:
                    raise ValueError(f"{region['name']}: {parsed.reason}")
                municipalities.extend(parsed.value)
            return _to_draft(
                "kyuden-td",
                pref.pref_code,
                pref.pref_name,
                ParsedPrefectureOutage(
                    municipalities=municipalities,
                    total_households=sum_known(municipalities),
                    reported_at=parse_kyuden_release_date(list_xml),
                ),
                "https://www.kyuden.co.jp/td_teiden/",
            )

        run("kyuden-td", pref.pref_code, kyuden_job)

    # 🐙 関西電力送配電 (全域 JSON が県の有無を決め、停電のある
    # 県だけ県別 JSON を取りに行く。全域ファイルが読めない・
    # 壊れているときは全県を見送る。政令市の区は市別 JSON で
    # 補い、取れなければ市止まり)
    reported_at: str | None = None
    try:
        reported_at = parse_kansai_last_modified(
            fetch(f"{KANSAI_BASE}lastmodified-HP.json")
        )
    except Exception:  # noqa: BLE001 (発表時刻は補助情報。取れなくても本体は流す)
        reported_at = None
    root_children: list | None = None
    root_error: str | None = None
    try:
        parsed_root = parse_kansai_tree(fetch(f"{KANSAI_BASE}00.json"), "00")
        if not parsed_root.ok:
            raise ValueError(parsed_root.reason)
        root_children = parsed_root.value.children if parsed_root.value else []
    except Exception as error:  # noqa: BLE001
        root_error = _describe_error(error)
    for pref in KANSAI_PREFECTURES:

        def kansai_job(pref=pref):
            if root_error is not None:
                raise ValueError(f"全域ファイル: {root_error}")
            active = any(
                c.code == pref.pref_code for c in (root_children or [])
            )
            if not active:
                return None  # この県は停電なし
            parsed = parse_kansai_tree(
                fetch(f"{KANSAI_BASE}{pref.pref_code}.json"), pref.pref_code
            )
            if not parsed.ok:
                raise ValueError(parsed.reason)
            if parsed.value is None:
                raise ValueError(
                    "全域ファイルで停電ありの県の県別ファイルが空です"
                )
            tree = parsed.value
            for city in tree.children:
                if (
                    city.code in KANSAI_WARD_CITY_CODES
                    and len(city.children) == 0
                ):
                    try:
                        city_parsed = parse_kansai_tree(
                            fetch(f"{KANSAI_BASE}{city.code}.json"), city.code
                        )
                        if city_parsed.ok and city_parsed.value is not None:
                            city.children = city_parsed.value.children
                    except Exception as error:  # noqa: BLE001
                        log_warn(
                            f"関西電力送配電 {city.name}の区別ファイルが読めません: "
                            f"{_describe_error(error)}"
                        )
            return _to_draft(
                "kansai-td",
                pref.pref_code,
                pref.pref_name,
                kansai_tree_to_parsed(tree, reported_at),
                KANSAI_INFO_URL,
            )

        run("kansai-td", pref.pref_code, kansai_job)

    # ⚡ 中国電力ネットワーク (停電中の市区町村はモーダルで地区詳細も取る)
    for pref in CHUGOKU_PREFECTURES:

        def chugoku_job(pref=pref):
            parsed = parse_chugoku_pref_page(fetch(pref.url), pref.pref_name)
            if not parsed.ok or parsed.value is None:
                raise ValueError(parsed.reason)
            value = parsed.value
            for muni in value.municipalities:
                if (muni.households or 0) <= 0 or not muni.detail_ref:
                    continue
                try:
                    detail = parse_chugoku_modal_page(
                        fetch(f"{CHUGOKU_MODAL_BASE}{muni.detail_ref}")
                    )
                    if detail.ok and detail.value:
                        muni.districts = [
                            d
                            for d in detail.value
                            if d.households is None or d.households > 0
                        ]
                except Exception as error:  # noqa: BLE001
                    log_warn(
                        f"中国電力ネットワーク {pref.pref_name}{muni.name} "
                        f"の地区詳細を取得できませんでした: {_describe_error(error)}",
                        "power-outage",
                    )
            return _to_draft(
                "chugoku-nw", pref.pref_code, pref.pref_name, value, pref.url
            )

        run("chugoku-nw", pref.pref_code, chugoku_job)

    # 🌺 沖縄電力 (地図の裏側の静的 XML API。県は1つだけ)
    def okiden_job():
        parsed = parse_okiden_map_xml(fetch(OKIDEN_API_URL))
        if not parsed.ok or parsed.value is None:
            raise ValueError(parsed.reason)
        return _to_draft("okiden", "47", "沖縄県", parsed.value, OKIDEN_INFO_URL)

    run("okiden", "47", okiden_job)

    return PowerOutageSnapshots(
        drafts=drafts, fetched_scopes=fetched_scopes, failures=failures
    )
