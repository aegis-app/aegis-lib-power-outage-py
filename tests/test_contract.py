"""契約テスト: Node 版 aegis-lib-power-outage との出力一致 (言語間契約)。

tests/fixtures/expected/ は Node 版 (dist ビルド) の変換器を実
フィクスチャへ通して得た出力そのもの。Python 版の出力
(to_dict() の辞書) がこれと完全一致することを固定する。
期待値の再生成は Node 版リポジトリで変換器をビルドし、
dist/src/convert.js の各パーサをフィクスチャへ通して JSON 化する
(手順は README 参照)。

📌 表現差の扱い:
- フィールド名は Node 版と同じ camelCase (to_dict が変換する)
- Node 版でキーが無い (undefined) フィールドは Python 版では
  None を保持し to_dict() から落とす (districts / detailRef)
- 数値は Python では int、期待値 JSON では数値として読み、
  == で一致する
- 失敗ケースは ok=False と理由 (reason) の文面まで一致を固定する
"""

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

import _bootstrap  # noqa: F401
from aegis_lib_power_outage import (
    ParsedMunicipality,
    count_deviation_ok,
    format_household_label,
    jst_iso,
    kansai_tree_to_parsed,
    parse_chuden_page,
    parse_chugoku_modal_page,
    parse_chugoku_pref_page,
    parse_hepco_page,
    parse_hokuriku_district_page,
    parse_hokuriku_page,
    parse_household_label,
    parse_japanese_datetime,
    parse_kansai_last_modified,
    parse_kansai_tree,
    parse_kyuden_region_list_xml,
    parse_kyuden_region_xml,
    parse_kyuden_release_date,
    parse_okiden_datetime,
    parse_okiden_map_xml,
    parse_tepco_city_xml,
    parse_tepco_pref_xml,
    parse_tepco_updated_at,
    parse_tohoku_city_json,
    parse_tohoku_pref_json,
    parse_yonden_page,
    sum_known,
    table_rows,
)

FIXTURES = Path(__file__).parent / "fixtures"
EXPECTED = FIXTURES / "expected"


def fx(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def expected(name: str):
    return json.loads((EXPECTED / f"{name}.json").read_text(encoding="utf-8"))


def ms(iso_z: str) -> int:
    return int(datetime.fromisoformat(iso_z.replace("Z", "+00:00")).timestamp() * 1000)


class NodeContractTest(unittest.TestCase):
    def assertContract(self, name, result):  # noqa: N802 (unittest 流の命名を避け内部用)
        self.assertEqual(result.to_dict(), expected(name))

    # ---- 東京電力 ----
    def test_東京電力_県別xml(self):
        self.assertContract(
            "tepco-pref-chiba",
            parse_tepco_pref_xml(fx("outage-tepco-chiba-nonzero.xml"), 59),
        )

    def test_東京電力_市区町村別xml(self):
        self.assertContract(
            "tepco-city-futtsu",
            parse_tepco_city_xml(fx("outage-tepco-futtsu-nonzero.xml")),
        )

    # ---- 北海道電力 ----
    def test_北海道電力_停電なし(self):
        self.assertContract(
            "hepco-zero",
            parse_hepco_page(fx("outage-hepco-zero.html"), ms("2026-12-02T10:00:00Z")),
        )

    def test_北海道電力_実停電(self):
        self.assertContract(
            "hepco-nonzero",
            parse_hepco_page(
                fx("outage-hepco-nonzero.html"), ms("2025-02-15T10:00:00Z")
            ),
        )

    # ---- 北陸電力 ----
    def test_北陸電力_県ページ(self):
        self.assertContract(
            "hokuriku-toyama-zero",
            parse_hokuriku_page(fx("outage-hokuriku-toyama-zero.html"), 15),
        )
        self.assertContract(
            "hokuriku-toyama-nonzero",
            parse_hokuriku_page(fx("outage-hokuriku-toyama-nonzero.html"), 15),
        )
        self.assertContract(
            "hokuriku-toyama-zero-full",
            parse_hokuriku_page(fx("outage-hokuriku-toyama-zero-full.html"), 15),
        )

    def test_北陸電力_地区詳細(self):
        self.assertContract(
            "hokuriku-district-zero",
            parse_hokuriku_district_page(fx("outage-hokuriku-district-zero.html")),
        )
        self.assertContract(
            "hokuriku-district-nonzero",
            parse_hokuriku_district_page(
                fx("outage-hokuriku-district-nonzero.html")
            ),
        )

    # ---- 四国電力 ----
    def test_四国電力(self):
        self.assertContract(
            "yonden-kagawa-zero",
            parse_yonden_page(fx("outage-yonden-kagawa-zero.html")),
        )
        self.assertContract(
            "yonden-kagawa-nonzero",
            parse_yonden_page(fx("outage-yonden-kagawa-nonzero.html")),
        )

    # ---- 九州電力 ----
    def test_九州電力(self):
        self.assertContract(
            "kyuden-list-c40",
            parse_kyuden_region_list_xml(fx("outage-kyuden-c40.xml")),
        )
        self.assertContract(
            "kyuden-region-zero",
            parse_kyuden_region_xml(fx("outage-kyuden-40-01-zero.xml"), 23),
        )
        self.assertContract(
            "kyuden-region-nonzero",
            parse_kyuden_region_xml(fx("outage-kyuden-40-01-nonzero.xml"), 23),
        )

    # ---- 東北電力 ----
    def test_東北電力(self):
        self.assertContract(
            "tohoku-pref-zero",
            parse_tohoku_pref_json(fx("outage-tohoku-04-zero.json"), "04", 39),
        )
        self.assertContract(
            "tohoku-pref-nonzero",
            parse_tohoku_pref_json(fx("outage-tohoku-04-nonzero.json"), "04", 39),
        )
        self.assertContract(
            "tohoku-city-zero",
            parse_tohoku_city_json(fx("outage-tohoku-city-zero.json")),
        )

    # ---- 中部電力 ----
    def test_中部電力(self):
        self.assertContract(
            "chuden-zero", parse_chuden_page(fx("outage-chuden-zero.html"))
        )
        self.assertContract(
            "chuden-nonzero", parse_chuden_page(fx("outage-chuden-nonzero.html"))
        )

    # ---- 関西電力 ----
    def test_関西電力(self):
        self.assertContract(
            "kansai-00-zero",
            parse_kansai_tree(fx("outage-kansai-00-zero.json"), "00"),
        )
        self.assertContract(
            "kansai-00-nonzero",
            parse_kansai_tree(fx("outage-kansai-00-nonzero.json"), "00"),
        )
        self.assertContract(
            "kansai-27-tree",
            parse_kansai_tree(fx("outage-kansai-27-nonzero.json"), "27"),
        )
        self.assertContract(
            "kansai-27100-tree",
            parse_kansai_tree(fx("outage-kansai-27100-nonzero.json"), "27100"),
        )
        tree = parse_kansai_tree(fx("outage-kansai-27-nonzero.json"), "27")
        self.assertTrue(tree.ok)
        parsed = kansai_tree_to_parsed(
            tree.value,
            parse_kansai_last_modified(fx("outage-kansai-lastmodified.json")),
        )
        self.assertEqual(parsed.to_dict(), expected("kansai-27-parsed"))

    # ---- 沖縄電力 ----
    def test_沖縄電力(self):
        self.assertContract(
            "okiden-zero", parse_okiden_map_xml(fx("outage-okiden-zero.xml"))
        )
        self.assertContract(
            "okiden-nonzero",
            parse_okiden_map_xml(fx("outage-okiden-nonzero.xml")),
        )
        self.assertContract(
            "okiden-disaster",
            parse_okiden_map_xml(fx("outage-okiden-disaster.xml")),
        )

    # ---- 中国電力 ----
    def test_中国電力(self):
        self.assertContract(
            "chugoku-31-zero",
            parse_chugoku_pref_page(fx("outage-chugoku-31-zero.html"), "鳥取県"),
        )
        self.assertContract(
            "chugoku-35-nonzero",
            parse_chugoku_pref_page(fx("outage-chugoku-35-nonzero.html"), "山口県"),
        )
        self.assertContract(
            "chugoku-modal-nonzero",
            parse_chugoku_modal_page(fx("outage-chugoku-35215-modal-nonzero.html")),
        )

    # ---- 解釈健全性の失敗 (理由の文面まで一致) ----
    def test_失敗ケース(self):
        cases = [
            ("fail-tepco-pref-html",
             lambda: parse_tepco_pref_xml("<html><body>メンテナンス中</body></html>", 59)),
            ("fail-tepco-pref-count",
             lambda: parse_tepco_pref_xml(fx("outage-tepco-chiba-nonzero.xml"), 20)),
            ("fail-tepco-city-html",
             lambda: parse_tepco_city_xml("<html><body>メンテナンス中</body></html>")),
            ("fail-hepco-noheader",
             lambda: parse_hepco_page("<html><body>移転しました</body></html>", ms("2026-12-02T10:00:00Z"))),
            ("fail-hokuriku-district",
             lambda: parse_hokuriku_district_page("<html></html>")),
            ("fail-yonden-404",
             lambda: parse_yonden_page("<html><body>404</body></html>")),
            ("fail-yonden-mixed",
             lambda: parse_yonden_page(fx("outage-yonden-kagawa-nonzero.html") + "<p>停電情報はありません</p>")),
            ("fail-yonden-shell",
             lambda: parse_yonden_page(fx("outage-yonden-kagawa-zero.html").replace("停電情報はありません", ""))),
            ("fail-tohoku-prefcode",
             lambda: parse_tohoku_pref_json(fx("outage-tohoku-04-zero.json"), "05", 25)),
            ("fail-tohoku-notjson",
             lambda: parse_tohoku_pref_json("not json", "04", 39)),
            ("fail-kansai-unknown",
             lambda: parse_kansai_tree('{"code":"00","name":"全域","number":10,"children":[{"code":"99","name":"不明県","number":10}]}', "00")),
            ("fail-kansai-html",
             lambda: parse_kansai_tree("<html>error</html>", "00")),
            ("fail-kansai-code",
             lambda: parse_kansai_tree('{"code":"26","name":"京都府","number":0}', "27")),
            ("fail-kansai-number",
             lambda: parse_kansai_tree('{"code":"27","name":"大阪府","number":"三百"}', "27")),
            ("fail-kyuden-region-count",
             lambda: parse_kyuden_region_xml(fx("outage-kyuden-40-01-zero.xml"), 5)),
            ("fail-okiden-result-type",
             lambda: parse_okiden_map_xml(fx("outage-okiden-zero.xml").replace("<result_type>0</result_type>", "<result_type>1</result_type>", 1))),
            ("fail-okiden-html",
             lambda: parse_okiden_map_xml("<html>error</html>")),
            ("fail-okiden-total",
             lambda: parse_okiden_map_xml(fx("outage-okiden-zero.xml").replace("<pref_power_cut_house>0</pref_power_cut_house>", "<pref_power_cut_house>100</pref_power_cut_house>", 1))),
            ("fail-chugoku-404",
             lambda: parse_chugoku_pref_page("<html><body>404</body></html>", "山口県")),
            ("fail-chugoku-no-updated",
             lambda: parse_chugoku_pref_page(fx("outage-chugoku-31-zero.html").replace("最終更新日時：2026年12月03日 05:40", "", 1), "鳥取県")),
            ("fail-chugoku-wrong-pref",
             lambda: parse_chugoku_pref_page(fx("outage-chugoku-35-nonzero.html"), "広島県")),
            ("fail-chugoku-mixed",
             lambda: parse_chugoku_pref_page(fx("outage-chugoku-35-nonzero.html").replace('<div class="u-ovy-a u-h-100p">', '<div class="u-ovy-a u-h-100p"><p class="C u-mt-10 u-fz-09e">現在発生中の<br class="u-pc">停電はありません。</p>', 1), "山口県")),
            ("fail-chugoku-nohref",
             lambda: parse_chugoku_pref_page(fx("outage-chugoku-35-nonzero.html").replace(' data-href="https://www.teideninfo.energia.co.jp/LWC31050/index/35215"', "", 1), "山口県")),
            ("fail-chugoku-modal-heading",
             lambda: parse_chugoku_modal_page(fx("outage-chugoku-35215-modal-nonzero.html").replace("停電発生状況", "別の見出し", 1))),
            ("fail-chugoku-modal-404",
             lambda: parse_chugoku_modal_page("<html><body>404</body></html>")),
        ]
        for name, call in cases:
            with self.subTest(name=name):
                self.assertContract(name, call())

    # ---- 補助関数 ----
    def test_補助関数(self):
        h = expected("helpers")
        label_inputs = [
            ("約200軒", "軒"), ("10戸未満", "軒"), ("約1,600戸", "軒"),
            ("-", "軒"), ("", "軒"), ("0戸", "軒"), ("調査中", "軒"),
            ("約500戸", "戸"), ("約 170 戸", "戸"), ("10軒未満", "軒"),
        ]
        self.assertEqual(
            [parse_household_label(raw, unit).to_dict() for raw, unit in label_inputs],
            h["householdLabels"],
        )
        format_inputs = [
            (1200, False, "軒", True), (10, True, "戸", False),
            (0, False, "軒", True), (20, False, "軒", True),
        ]
        self.assertEqual(
            [format_household_label(*args) for args in format_inputs],
            h["formatLabels"],
        )
        deviation_inputs = [
            (59, 59), (5, 59), (15, 15), (3, 15),
            (23, 23), (0, 0), (44, 44), (100, 44),
        ]
        self.assertEqual(
            [count_deviation_ok(a, e) for a, e in deviation_inputs],
            h["deviations"],
        )

        def muni(households):
            return ParsedMunicipality(
                name="x", households=households, households_label="",
                less_than=False,
            )

        self.assertEqual(
            [
                sum_known([muni(10), muni(None), muni(5)]),
                sum_known([muni(None)]),
                sum_known([]),
            ],
            h["sums"],
        )
        self.assertEqual(jst_iso(2026, 12, 2, 18, 35), h["jstIso"])
        self.assertEqual(
            [
                parse_japanese_datetime(t)
                for t in ("2026年12月2日 18:35 現在", "2026年12月2日18時00分", "なし")
            ],
            h["japaneseDateTimes"],
        )
        self.assertEqual(
            [
                parse_tepco_updated_at(fx("outage-tepco-chiba-nonzero.xml")),
                parse_tepco_updated_at("<x/>"),
            ],
            h["tepcoUpdatedAt"],
        )
        self.assertEqual(
            parse_kyuden_release_date(fx("outage-kyuden-c40.xml")),
            h["kyudenReleaseDate"],
        )
        self.assertEqual(
            [
                parse_kansai_last_modified(fx("outage-kansai-lastmodified.json")),
                parse_kansai_last_modified("not json"),
                parse_kansai_last_modified('{"datetime":123}'),
            ],
            h["kansaiLastModified"],
        )
        self.assertEqual(
            [
                parse_okiden_datetime(t)
                for t in ("2026年12月2日 19時現在", "2026年12月2日 19時5分現在", "現在の停電状況")
            ],
            h["okidenDatetimes"],
        )
        self.assertEqual(
            table_rows("<table><tr><th>a</th></tr><tr><td>1</td><td>2</td></tr></table>"),
            h["tableRows"],
        )


if __name__ == "__main__":
    unittest.main()
