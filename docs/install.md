# インストールと初期設定

[README の手順](../README.md#手元で試す)で手元にソースと仮想環境を準備します。以下の `python` はその環境の実行ファイルです。Windowsでは `.\.venv\Scripts\python.exe`、macOS / Linux では `.venv/bin/python` に読み替えられます。アプリのルートで作業します。

## 1. 空の環境で試す

`python --version` と `python -m pip check` を確認します。パッケージは [requirements.txt](../requirements.txt) で固定しています。推奨構成は Python 3.14、SQLite、ローカルディスクです。実行時の外部APIやCDNは不要です。ブラウザはJavaScriptとCookieを有効にします。

`DENCHOBOX_COOKIE_SECURE=0` を設定した状態で `python manage.py run` を実行し、同じ端末の http://127.0.0.1:8080/ にアクセスします。初期設定の画面は [M-2](manual.md#m-2) を参照してください。既にデータがあるときは同じ保存先でログイン画面が開きます。

## 2. 架空の取引データを試す

別の端末ウィンドウで専用の空フォルダを使用します。デモでは認証情報が公開され、ワンクリックで管理者にもなれます。実データを入れたり、外部へ公開したりしないでください。

```powershell
$env:DENCHOBOX_DATA = Join-Path $PWD "demo-data"
$env:DENCHOBOX_DEMO = "1"
$env:DENCHOBOX_COOKIE_SECURE = "0"
.\.venv\Scripts\python.exe manage.py demo-seed
.\.venv\Scripts\python.exe manage.py run --port 8081
```

```sh
export DENCHOBOX_DATA="$PWD/demo-data" DENCHOBOX_DEMO=1 DENCHOBOX_COOKIE_SECURE=0
.venv/bin/python manage.py demo-seed
.venv/bin/python manage.py run --port 8081
```

http://127.0.0.1:8081/ にアクセスします。管理者 `demo` / `demo-pass-2026`、一般 `keiri` / `keiri-pass-2026`、閲覧者 `zeirishi` / `zeirishi-pass-2026` を使えます。再起動時は `run` のみ実行します。初期化は停止後、同じデモ環境で `python manage.py demo-reset --yes` を実行します。デモのDBと登録原本が消去されます。終了後は端末を閉じてください。

## 3. 設定

[config.ini.example](../config.ini.example) は任意です。設定は環境変数、保存先の `config.ini`、ソース直下の `config.ini`、既定値の順に優先されます。パスは絶対パスを指定します。

| 環境変数 | 既定値と用途 |
|---|---|
| `DENCHOBOX_DATA` | ソース直下の `data`。DB、鍵、設定、原本を置く専用ディレクトリ |
| `DENCHOBOX_FILES` | 保存先の `files`。バックアップ復元を利用する場合は既定のまま |
| `DENCHOBOX_DB_URL` | 空で SQLite。外部DBは後述 |
| `DENCHOBOX_SECRET` | 未指定なら保存先に `secret.key` を自動生成。手動指定時は32文字以上の強い乱数を秘密管理基盤から渡す |
| `DENCHOBOX_COOKIE_SECURE` | `1`。試用中のループバックHTTPだけ `0` |
| `DENCHOBOX_MAX_UPLOAD_MB` | 原本1件20 MiB。POST全体はその5倍＋1 MiBまで |
| `DENCHOBOX_DEMO` | `0`。デモ環境だけ `1` |
| `DENCHOBOX_BASE_PATH` | 空。例 `/denchobox`。プロキシ側で接頭辞を取り除いて転送 |
| `DENCHOBOX_SOURCE_URL` | 上流リポジトリ。改変版では対応ソースの取得先を HTTPS で指定 |

プラグインはデフォルトで無効です。[カスタマイズ](customization.md)の設定は、サーバー管理者が内容を確認したものだけを読み込んでください。

## 4. 本番向けの構成例

[暗号化と外部保管の手順](production.md)を先に確認します。以下は新規の場合です。既存の平文DBには `encrypt-copy` を使用します。

専用OSユーザーで実行し、ソースを読み取り専用にします。WebサーバーからはアプリのWSGIポートだけに転送し、リポジトリを静的配信しないでください。サーバー・定期処理の時刻を同期し、タイムゾーンを日本時間に揃えます。以下は Linux の例です。`/var/lib/denchobox` は事前に専用ユーザー所有・モード700で作ります。鍵用に `/etc/denchobox` も同様に用意します。

```sh
cd /opt/denchobox
umask 077
export DENCHOBOX_DATA=/var/lib/denchobox DENCHOBOX_DEMO=0 DENCHOBOX_COOKIE_SECURE=1 TZ=Asia/Tokyo
export DENCHOBOX_PRODUCTION=1 DENCHOBOX_KEY_FILE=/etc/denchobox/production.key
.venv/bin/python -m pip install -r requirements-production.txt
.venv/bin/python manage.py keygen "$DENCHOBOX_KEY_FILE"
.venv/bin/python manage.py init
.venv/bin/waitress-serve --listen=127.0.0.1:8080 wsgi:application
```

1. `init` は事業者名・管理者ID・表示名・パスワードを尋ねます。管理者の作成後にサービスを起動します。常駐化する場合も同じ環境変数と作業ディレクトリ、専用ユーザーを指定します。
2. HTTPS終端でホスト名を限定し、HTTPからの転送、接続元制限、ログインのレート制限、リクエストサイズ上限を設定します。検索語やCookie・リクエスト本文をアクセスログに保存しないでください。アプリはWSGIの `REMOTE_ADDR` を記録します。プロキシ利用時はプロキシ側の記録も保護します。
3. 管理者でログインし、残りの初期設定を完了します。本番モードではDBが存在しない場合、Web起動時に新しいDBは作成しません。初期導入時以外はマウントと保存先を先に確認してください。本番モードの管理者には二要素認証が必須です。「アカウント」で登録し、次の確認コードで再ログインを確認します。廃棄には別の管理者が必要です。
4. [運用手順](operation.md)に従って保存先の権限、バックアップ、復元、外部の控えとの照合を確認します。管理コマンドにもサービスと同じ環境を渡してください。

### 互換構成の注意

- PostgreSQL 連携は実験的で、本番モードでは使用できません。別途ドライバーが必要です。SQLite用の追記制限トリガ・DBバックアップ・復元は適用されません。ZIPには原本しか入らないため、DB側の権限設定、追記制限、`pg_dump`、同一時点の復元手順を別途用意してください。証憑を扱う推奨構成はSQLiteです。
- レンタルサーバー用に `index.cgi` と Apache 2.4 向けの `.htaccess` があります。利用時は公開領域に入口だけを置き、`index.cgi` の `HERE` を非公開のソースへの絶対パスに、シバンを仮想環境の Python に変更します。保存先も非公開にします。HTTPSとアクセス制限を検証できない環境では運用しないでください。

## 5. 困ったとき

- ログイン画面に戻る場合はURL・HTTPS・Secure Cookie・ブラウザのCookie設定を確認します。403の場合は再読み込みし、本番の初期作成には `init` を使用します。
- パスワードを忘れたときは、サーバー管理者が本人確認後に `python manage.py reset-password ログインID` を実行します。既存セッションと二要素認証が解除されるので再設定します。
- ファイルを登録できない場合は拡張子、空ファイル、サイズ、ディスクの空き、書込み権限を確認します。整合性エラーのときは上書きせず[異常時の手順](operation.md)に進みます。
