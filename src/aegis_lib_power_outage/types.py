"""停電情報のイベント型 (Node 版 aegis-lib-power-outage の types の Python 版)。

📌 封筒 (A2sEventBase) を含むフィールド名・規則は Node 版と同一に
保ち、`to_dict()` は Node 版のオブジェクトと同じ camelCase の
フィールド名で辞書を返す (言語間契約。tests/test_contract.py で
Node 版の出力と一致することを固定している)。

📌 省略規則: Node 版でキーが存在しない (undefined) フィールドは
Python 版では None を保持し、`to_dict()` から落とす。値が入って
いる (空リストを含む) 場合はそのまま出す。地区 (districts) と
詳細参照 (detail_ref) がこの規則の対象。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# 🏢 対象事業者の識別子 (キーとスコープに使う)
PowerOutageUtilityId = Literal[
    "tepco-pg",  # 東京電力パワーグリッド
    "hepco-nw",  # 北海道電力ネットワーク
    "tohoku-nw",  # 東北電力ネットワーク
    "hokuriku-td",  # 北陸電力送配電
    "chuden-pg",  # 中部電力パワーグリッド
    "yonden-td",  # 四国電力送配電
    "kyuden-td",  # 九州電力送配電
    "kansai-td",  # 関西電力送配電
    "chugoku-nw",  # 中国電力ネットワーク
    "okiden",  # 沖縄電力
]

# 🔄 遷移の注記 (ハブが配信時にだけ付ける。保存はしない)
PowerOutageTransition = Literal[
    "occurred",  # 新規発生 (前回は県内に停電なし)
    "grew",  # 合計戸数が増えた
    "shrank",  # 合計戸数が減った (部分復旧)
    "changed",  # 戸数は同等だが内訳が変わった
    "recovered",  # 全復旧 (このイベントは保存されず配信のみ)
]


@dataclass
class PowerOutageDistrict:
    """地区 (町域) 単位の内訳。出典に地区別の情報がある場合のみ。"""

    # 🗾 地区名 (町域名・住所表記など出典の表記のまま)
    name: str
    # 🔢 停電戸数 (出典が数値を出さない場合は None)
    households: int | None
    # 🏷️ 表示用の戸数文字列 (例: "約200戸" / "10戸未満"。数値が無い場合は "")
    households_label: str
    # 🔢 「未満」表記かどうか (households は上限値として読む)
    less_than: bool

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "households": self.households,
            "householdsLabel": self.households_label,
            "lessThan": self.less_than,
        }


@dataclass
class PowerOutageMunicipality:
    """市区町村単位の内訳 (停電中または戸数不明で影響があるものだけ)。

    Node 版では変換結果 (ParsedMunicipality) とイベントの内訳で
    同じ形を使い、変換結果だけが detail_ref (地区詳細の参照、
    内部用) を持ちうる。下書き化・イベント化の際に落とす。
    """

    # 🗾 市区町村名 (出典の表記のまま。政令市の区は区まで含む)
    name: str
    # 🔢 停電戸数 (出典が市区町村別の数値を出さない場合は None)
    households: int | None
    # 🏷️ 表示用の戸数文字列 (例: "約1,200戸" / "10戸未満")
    households_label: str
    # 🔢 「未満」表記かどうか (households は上限値として読む)
    less_than: bool
    # 🏘️ 地区別内訳 (出典にある場合のみ。無い場合は None = キーなし)
    districts: list[PowerOutageDistrict] | None = None
    # 🔗 地区詳細の参照 (内部用。下書き化の際に落とす)
    detail_ref: str | None = None

    def to_dict(self) -> dict:
        result: dict = {
            "name": self.name,
            "households": self.households,
            "householdsLabel": self.households_label,
            "lessThan": self.less_than,
        }
        if self.districts is not None:
            result["districts"] = [d.to_dict() for d in self.districts]
        if self.detail_ref is not None:
            result["detailRef"] = self.detail_ref
        return result


# 🏙️ 変換結果の市区町村はイベントと同じ形 (Node 版 ParsedMunicipality)
ParsedMunicipality = PowerOutageMunicipality
# 🏘️ 変換結果の地区も同じ形 (Node 版 ParsedDistrict)
ParsedDistrict = PowerOutageDistrict


@dataclass
class ParsedPrefectureOutage:
    """県単位のパース結果 (Node 版 ParsedPrefectureOutage)。"""

    # 🏙️ 市区町村の全件 (戸数 0 を含む)
    municipalities: list[PowerOutageMunicipality]
    # 🔢 県内の合計停電戸数 (数値が1件も無い場合は None)
    total_households: int | None
    # 🕐 出典データの時点 (ISO 8601。出典に無い場合は None)
    reported_at: str | None

    def to_dict(self) -> dict:
        return {
            "municipalities": [m.to_dict() for m in self.municipalities],
            "totalHouseholds": self.total_households,
            "reportedAt": self.reported_at,
        }


@dataclass
class HouseholdCount:
    """戸数表記の解釈結果 (Node 版 HouseholdCount)。"""

    households: int | None
    label: str
    less_than: bool

    def to_dict(self) -> dict:
        return {
            "households": self.households,
            "label": self.label,
            "lessThan": self.less_than,
        }


@dataclass
class KansaiAreaNode:
    """関西電力送配電の木のノード (Node 版 KansaiAreaNode)。"""

    code: str
    name: str
    households: int | None
    less_than: bool
    children: list[KansaiAreaNode] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "households": self.households,
            "lessThan": self.less_than,
            "children": [c.to_dict() for c in self.children],
        }


@dataclass
class PowerOutageDraft:
    """停電イベントの下書き (封筒の id / source / sources /
    received_at / updated_at と transition を除いたもの。
    Node 版 PowerOutageDraft 相当)。
    """

    kind: Literal["power-outage"]
    # 🌍 同一視キー ("power-outage:<事業者>:<県コード>")
    key: str
    # 🏢 事業者
    utility_id: PowerOutageUtilityId
    # 🏢 事業者名 (表示用)
    utility_name: str
    # 📍 都道府県コード (JIS X 0401 の2桁)
    pref_code: str
    # 📍 都道府県名
    pref_name: str
    # 🔌 状態 (recovered は配信専用で保存されない)
    status: Literal["ongoing", "recovered"]
    # 🏙️ 停電中の市区町村 (戸数が 0 の市区町村は含まない)
    municipalities: list[PowerOutageMunicipality]
    # 🔢 県内の合計停電戸数 (出典の公表値の合計。丸め・未満を含む
    # ため目安値。数値が1件も取れない場合は None)
    total_households: int | None
    # 🏷️ 合計の表示用文字列 (例: "約1,240戸"。合計が None の場合は "")
    total_households_label: str
    # 🕐 出典データの時点 (ISO 8601。出典に時刻が無い場合は None)
    reported_at: str | None
    # 🕐 代表時刻 (= reported_at。無い場合は "")
    time: str
    # 🌐 出典ページの URL (代表)
    source_url: str

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "key": self.key,
            "utilityId": self.utility_id,
            "utilityName": self.utility_name,
            "prefCode": self.pref_code,
            "prefName": self.pref_name,
            "status": self.status,
            "municipalities": [m.to_dict() for m in self.municipalities],
            "totalHouseholds": self.total_households,
            "totalHouseholdsLabel": self.total_households_label,
            "reportedAt": self.reported_at,
            "time": self.time,
            "sourceUrl": self.source_url,
        }


@dataclass
class PowerOutageEvent(PowerOutageDraft):
    """停電イベント (封筒つき。Node 版 PowerOutageEvent 相当)。"""

    # 🌍 ハブが割り当てる安定 ID
    id: str = ""
    # 📡 主たる取り込み経路
    source: str = ""
    # 📡 寄与した取り込み経路の全集合
    sources: list[str] = field(default_factory=list)
    # 🕐 ハブの受信時刻 (ISO 8601)
    received_at: str = ""
    # 🕐 ハブの更新時刻 (ISO 8601)
    updated_at: str = ""
    # 🔄 遷移の注記 (ハブが配信時にだけ付ける。保存されない)
    transition: PowerOutageTransition | None = None

    def to_dict(self) -> dict:
        result = super().to_dict()
        result["id"] = self.id
        result["source"] = self.source
        result["sources"] = list(self.sources)
        result["receivedAt"] = self.received_at
        result["updatedAt"] = self.updated_at
        if self.transition is not None:
            result["transition"] = self.transition
        return result
