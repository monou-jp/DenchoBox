# DenchoBox

小規模な事業者が、電子取引で受け渡した請求書や領収書などを原本のまま保存し、取引日・金額・取引先で探せるWebアプリです。Python と SQLite で動作します。ブラウザ用ライブラリは同梱しています。

![DenchoBox のホーム画面の例](docs/images/02_home.png)

- 複数の原本を登録し、ファイル名やPDFから読み取った候補を確認して確定
- 訂正理由と変更前後の記録、差し替えた全版の保存、取り消しと復元
- 条件検索、印刷、CSV・ZIP出力、税理士などの月次確認
- 権限管理、TOTPによる二要素認証、原本と履歴・操作ログの整合性検証

**1環境で1事業者が利用する設計です。** 全利用者が確定済みの全取引を閲覧・ダウンロードできます。事業者や部門をまたぐアクセス制限はありません。紙のスキャナ保存や帳簿自体の電子保存は対象外です。JIIMA認証は未取得です。法令適合や証拠能力を保証するものではありません。

## 手元で試す

Python 3.12〜3.14 と Git を用意し、新しいフォルダに取得します。GitHub公開後は次のコマンドが使えます。ソースZIPの場合は展開先で仮想環境の作成から始めてください。

```sh
git clone https://github.com/monou-jp/DenchoBox.git
cd DenchoBox
```

**Windows PowerShell**

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:DENCHOBOX_COOKIE_SECURE = "0"
.\.venv\Scripts\python.exe manage.py run
```

**macOS / Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DENCHOBOX_COOKIE_SECURE=0 .venv/bin/python manage.py run
```

1. [ローカル画面](http://127.0.0.1:8080/) を開き、事業者名・管理者ID・パスワードを登録します。保存条件を選び、書類の種類などを確認します。追加ユーザーは空欄でも完了できます。
2. 「入れる」で [サンプルPDF](tools/sample.pdf) を選び、試用データとして登録します。取引日 `2026-09-05`、金額 `33000`、取引先「サンプル商事」を入力して確定し、「探す」で検索します。
3. 「管理 → 整合性チェック」で確認します。終了は Ctrl+C です。データは `data/` に残ります。PowerShell では終了後に `Remove-Item Env:DENCHOBOX_COOKIE_SECURE` で試用設定を解除します。

HTTP と開発サーバーは端末内の試用専用です。試用したDBを本番に転用しないでください。実運用では別の保存先を用意し、[本番の暗号化・外部監査の手順](docs/production.md)に従って鍵を生成し、**公開前に `manage.py init` を実行**してHTTPSで運用します。試用手順だけではDBや原本は暗号化されません。

## ドキュメント

| 目的 | 読むもの |
|---|---|
| デモ、設定、サーバー導入 | [インストール](docs/install.md) |
| 登録・検索・出力・訂正 | [操作マニュアル](docs/manual.md) |
| 本番環境、暗号化移行、鍵交換、監査ログの外部保管 | [本番導入・復旧](docs/production.md) |
| バックアップ・復元・定期検証 | [運用マニュアル](docs/operation.md) |
| 権限と保護範囲、脆弱性の報告 | [セキュリティ](SECURITY.md) |
| リリースでの変更・既存環境の移行 | [変更履歴](CHANGELOG.md) |
| 機能と制度の照合に使う参考資料 | [要件対応表（未検証項目あり）](docs/requirements_table.md)・[認証検討用メモ](docs/for_forks_certification.md) |
| 拡張・開発・公開 | [カスタマイズ](docs/customization.md)・[参加方法](CONTRIBUTING.md)・[公開チェックリスト](docs/release.md) |

## ライセンス

Copyright © 2026 門王 (monou.jp)

- OSS版は **GNU Affero General Public License v3.0 or later**（`AGPL-3.0-or-later`）です。[全文](LICENSE)と[著作権表示](NOTICE)をご確認ください。商用利用も可能です。改変版をネットワーク経由で利用させる場合には、利用者にその版の対応ソースを無償で取得できる方法を明示してください（[第13条](https://spdx.org/licenses/AGPL-3.0-or-later.html)）。設定 `source_url` で画面下部のリンクを変更できます。
- ソースコードの公開・提供を条件としない**有償の独自ライセンス**を別途契約で提供します。契約条件、導入支援、カスタマイズについては[門王にお問い合わせください](https://monou.jp/contact)。
- [同梱ライブラリ](THIRD_PARTY.md)にはそれぞれの条件があります。PR提出には[コントリビューター同意書](CLA.md)への明示的な同意が必要です。
