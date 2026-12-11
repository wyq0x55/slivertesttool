---
name: sils-procedure-draft
description: Analyze Japanese SILS objectives with local Qwen, identify actual external stimuli, independent design oracles and needed SBS bindings even when SBS is empty, then author authorized native Silver procedures through silver-cli.
---

# SILS：意味解析 → モデル境界 → ネイティブ手順

1. **手順の意味を先に決める。** 設計の原文から刺激・期待・タイミングを、対象コードから外部入力と観測までの経路を調べる。判定値を実装の値や過去の合格例から写さない。入力値は根拠のある範囲から自分で選び、依頼者に入力させない。CAN 受信とデコード済み内部変数の上書き、実際の端子と演算結果バッファへの代入は別の試験である。
2. **SBS が空でもここまでを捨てない。** [意味・境界の応答契約](references/surface-protocol.txt) で設計用例と必要な刺激/観測/トリガを別々に出す。期待は独立した仕様、SBS は到達経路。モデルからは事実がある範囲だけを示し、名前・方向・型・周期・アドレスを創作しない。既存 host.sbs は構文の参考に限る。必要な modify を提案することは、ファイル変更・エクスポート済み・実機能確認ではない。
3. **登録する場合はネイティブ形式を使う。** [ネイティブ手順の作業](references/native-skill.txt) と [書式](references/native-protocol.txt) に従い、対象で裏付けられた定数、関数、I/O を使う。参照プロジェクトは構造のみ。対象行の元の ID/UUID/バージョンを固定した silver-cli の書込みに限り、直後に読み戻す。意味解析ファイルやコメントを登録済み手順と呼ばない。

すべての私有資料を扱う生成は、指定の Pi + 会社ローカル Qwen、高推論・ツールなし・外部フォールバックなし。**意味を導出済み／バインド候補／登録済み／実行済み・合格**を区別する。[運用・検証](../../../docs/sils-native-procedures.md)。明示的に非実行の旧設計形式が必要なら [設計用例の互換モード](../../../docs/sils-workflow-procedures.md)。
