# aegis-lib-power-outage (Python 版)

停電情報 (一般送配電事業者10社の公開ページ) の取り込みライブラリの
Python 版。Node 版 `aegis-lib-power-outage` の移植で、外部の開発者が
自分のプログラムへ解析処理を組み込めるよう、両言語で同じ挙動を
提供する (二言語方針は `https://github.com/aegis-app/aegis-lib-core/blob/main/SPLIT-PLAN.md` 参照)。

対象事業者: 東京電力パワーグリッド / 北海道電力ネットワーク /
東北電力ネットワーク / 北陸電力送配電 / 中部電力パワーグリッド /
四国電力送配電 / 九州電力送配電 / 関西電力送配電 /
中国電力ネットワーク / 沖縄電力 (全10社)。

- 変換 (`convert`): 事業者ごとの静的 HTML / XML / JSON を県単位の
  「市区町村 → (地区)」構造へそろえる。解釈健全性 (parse-health)
  を満たさない応答は `ok=False` で返す (理由の文面まで Node 版と
  一致)
- 巡回 (`source`): `fetch_power_outage_snapshots()` が県単位の下書き
  (PowerOutageDraft) と、健全に取得できたスコープ (事業者×都道府県)
  の集合 (fetched_scopes) を返す。失敗したスコープは
  fetched_scopes から外れる。Node 版と同じく全スコープを直列に
  巡回するため、並び順まで同一になる
- 型 (`types`): `PowerOutageEvent` / `PowerOutageDraft` /
  `PowerOutageUtilityId` (dataclass。属性は snake_case、
  `to_dict()` が Node 版と同一の camelCase 辞書を返す)

依存: `aegis-lib-core` (Python 版。ログ・取得)、Python 標準
ライブラリのみ (Python 3.11+)

## 使い方 (Python)

```python
from aegis_lib_power_outage import fetch_power_outage_snapshots

snapshots = fetch_power_outage_snapshots()
for draft in snapshots.drafts:
    print(draft.utility_name, draft.pref_name, draft.total_households_label)
```

変換だけを使う場合 (取得は自前で行う組み込み):

```python
from aegis_lib_power_outage import parse_tepco_pref_xml

parsed = parse_tepco_pref_xml(open("08000000000.xml").read(), 44)
if parsed.ok:
    print(parsed.value.total_households, parsed.value.reported_at)
```

## 使い方 (Node 版・参考)

```ts
import { fetchPowerOutageSnapshots } from "aegis-lib-power-outage";

const snapshots = await fetchPowerOutageSnapshots();
for (const draft of snapshots.drafts) {
  console.log(draft.utilityName, draft.prefName, draft.totalHouseholdsLabel);
}
```

## Node 版との契約 (言語間契約テスト)

- フィクスチャ (各社の実ページ・実データ) は Node 版と同一の
  ものを同梱する
- `tests/fixtures/expected/` は Node 版の変換器 (dist ビルド) の
  出力そのもので、Python 版の出力が完全一致することを
  `tests/test_contract.py` で固定している。再生成手順: Node 版
  リポジトリで `npm run build` し、`dist/src/convert.js` の各
  パーサを同梱フィクスチャへ通して戻り値を JSON 化する
  (失敗ケースは Node 版テストと同じ文字列差し替えを入力へ
  適用して得る)
- 巡回の作法は `tests/test_source.py` (Node 版 source テストの
  鏡像、URL スタブで全事業者を巡回) で固定している

## Node 版との表現差

- 既定の取得 (`source` の fetch) は aegis-lib-core (Python 版)
  の fetch_text (User-Agent + 15秒) を使う。Node 版の既定取得に
  ある 403 時の curl フォールバックと送信プロキシ
  (A2S_OUTAGE_PROXY_URL) は Python 版 core 未移植のため含まない
  (SPLIT-PLAN §7)。必要な場合は取得関数を差し替えること
- 正規表現の数字は JavaScript の `\d` と同じ ASCII 数字に限定
  している (Python の `\d` は全角数字にも一致するため)。
  JSON の NaN / Infinity リテラルは Node 版の JSON.parse と
  同様に解釈失敗とする
- 上記以外の出力差は無い (全フィクスチャ・全失敗ケースで
  Node 版と完全一致を契約テストで確認済み)

## テスト

```sh
python -m unittest discover -s tests   # 34件 (契約15 + 巡回17 + 変換鏡像2)
```
