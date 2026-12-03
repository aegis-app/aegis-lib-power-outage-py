"""テスト: 停電情報の変換 (Python 版)。

Node 版 aegis-lib-power-outage の tests/convert.test.ts のうち、
フィクスチャの差し替えで作るケース (契約テストの期待値ファイル
に無いもの) の鏡像。フィクスチャそのものへの変換結果は
tests/test_contract.py が Node 版の出力と完全一致で固定している。
"""

import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from aegis_lib_power_outage import (
    parse_chuden_page,
    parse_tepco_pref_xml,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class ConvertMirrorTest(unittest.TestCase):
    def test_東京電力_県別xmlの戸数を落とせば全市区町村0件で健全(self):
        zero = fixture_text("outage-tepco-chiba-nonzero.xml").replace(
            "<停電軒数>20</停電軒数>", ""
        )
        parsed = parse_tepco_pref_xml(zero, 59)
        self.assertTrue(parsed.ok)
        self.assertEqual(parsed.value.total_households, 0)
        self.assertTrue(
            all(m.households == 0 for m in parsed.value.municipalities)
        )

    def test_中部電力_県セクション欠落は失敗(self):
        broken = fixture_text("outage-chuden-zero.html").replace(
            "<h3>長野県</h3>", "", 1
        )
        self.assertFalse(parse_chuden_page(broken).ok)


if __name__ == "__main__":
    unittest.main()
