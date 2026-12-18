# プラグイン

このフォルダに `名前.py` を置き、`data/config.ini` で有効にすると起動時に読み込まれます。

```ini
[custom]
plugins = timestamp_example, tcheck_link
```

使えるフック（引数）は `denchobox/hooks.py` の先頭に一覧があります。

| フック | 用途の例 |
|---|---|
| `suggest(out, filename, text)` | 取引先ごとの独自の読み取りルール、OCR 連携 |
| `file_stored(file_version, user)` | タイムスタンプ付与、ウイルスチェック |
| `record_confirmed(record, user)` | 会計ソフトへの自動連携、Slack 通知 |
| `record_updated(record, before, after, user)` | 訂正の通知 |
| `export_columns(columns)` | 一覧 CSV に会計ソフト用の列を追加 |
| `check_invoice_no(invoice_no)` | 登録番号の実在確認（Tチェック・国税庁 Web-API） |
| `nav_items(items, user)` | メニュー追加 |
| `register_routes(app)` | 独自画面・API の追加 |

プラグインが例外を出しても本体の保存処理は止まりません（ログに記録されます）。

**注意（認証申請を目指す場合）**: 保存・訂正・検索・表示の動きを変えるプラグインを入れた場合は、操作マニュアルと要件対応表も更新してください。
