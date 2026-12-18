# テンプレートの差し替え

`denchobox/templates/` と同じ相対パス・同じ名前のファイルをここに置くと、本体より優先して使われます。
本体を更新しても、ここに置いた差し替えは上書きされません。

例
- `base.html` … ロゴ・配色・フッターを自社仕様に
- `docs/regulation.txt` … 事務処理規程のひな形を自社版に
- `search_print.html` … 一覧印刷の帳票レイアウトを変更

色だけ変えたい場合は `base.html` を差し替えず、`static/app.css` の `:root` の変数（`--dbx-accent` など）を上書きする CSS を追加するのが簡単です。
