---
name: sils-procedure-draft
description: Author and persist Japanese Silver-native procedures through silver-cli. Learn only structure from a reference project, derive constants, function bodies and I/O from independent design and Build evidence using company-local Qwen, and verify the target readback.
---

# Silver ネイティブ手順（登録と実行は別）

「手順を書き込む」はファイルや設計案の納品ではない。ユーザーが指定した既存の検証プロジェクト・行の **steps** に `silver-cli` で登録し、サーバーから読み戻す。登録したことを、Silverで実行した・合格したと報告しない。

1. 最初に同じサーバーの公式 CLI で参照行の `steps show` と `project context`、対象行と対象プロジェクトの const / lib / io を読む。**参照プロジェクトが教えるのは構造だけ**（列順、配列、引数、関数呼出しの組み方）。参照側の値、信号経路、定数名、関数名・本体、判定結果を、生成モデルの候補表、期待値やコピー元にしない。
2. 会社指定の Pi + local Qwen、高推論・ツールなし・外部フォールバックなし。対象の設計書・実装・実際のインターフェース定義から、入力信号、値、観測対象、独立した期待結果を自分で選ぶ。依頼者に値を書かせない。必要な定数と関数も対象プロジェクト用に導出し、引数・戻り・I/O・入れ子の呼出しを追跡する。ソースの変数名を勝手に Silver パスへ変換しない。実測値や実装結果を正解にしない。
3. ネイティブの [出力契約](references/native-protocol.txt) に従う。操作欄は説明であり信号操作ではない。入力・期待列の位置とヘッダーをそろえる。タイミング「以内」と「維持」を取り違えない。単一時刻や複数ケースを根拠なく別の意味に変換しない。不足時は具体的な不足を明示し、見かけだけの手順を登録しない。
4. 対象にない必須資源は、出典と最小依存関係をまとめ、**独立に生成した**必要分の追加だけを別に扱う。許可前に追加しない。参照側の表を移植しない。対象を再取得してから再検証する。既存の手順・ID・他の列を上書きしない。
5. 書込みを許可されたら、オフライン検証済みのネイティブ文書について、バックアップ時の行バージョンを固定した公式 CLI の PATCH を使う。書込み先、ID、バージョン、steps 以外の不変性を読み戻しで確認する。`VERSION_CONFLICT` や送信結果不明時に自動再試行しない。Silver の起動、モデル紐付け、合否・承認の変更は別操作。

[運用手順](../../../docs/sils-native-procedures.md)。非実行の設計案だけを明示的に求められた場合に限り [設計案モード](../../../docs/sils-workflow-procedures.md) を使う。
