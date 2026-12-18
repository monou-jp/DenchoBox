# 本番の暗号化と監査ログの外部保管

本番は1事業者ごとに専用のOSアカウント、ローカルディスク上のSQLite、専用の鍵と外部保管先を割り当てます。試用環境・公開デモと共有しないでください。暗号化機能を使うときは `requirements-production.txt` をインストールします。

| 対象 | 保護の方法 | 注意点 |
|---|---|---|
| DB | [SQLCipher 4](https://www.zetetic.net/sqlcipher/sqlcipher-api/) を全接続で使用。接続時に暗号化エンジンとスキーマの読み取りを確認 | DBはローカルディスクに置く。PostgreSQLには適用しない |
| 原本 | [libsodium secretstream](https://doc.libsodium.org/secret-key_cryptography/secretstream) の XChaCha20-Poly1305。分割して暗号化し、読み出し時に終端と登録時のSHA-256を検証 | ファイルパスは平文のSHA-256由来。同一ファイルの存在、サイズ、更新時刻は推測可能 |
| バックアップ | DBと原本を暗号化したまま格納し、アーカイブ全体も暗号化・認証した `.dbx` | 秘密鍵を含まない。同じ保存用鍵で復元。試用モードの平文ZIPとは互換性なし |
| 監査 | 訂正削除履歴と操作ログの全行を暗号化し、外部の専用ディレクトリに追加。既存の全行を同期ごとに照合 | 別途スケジュールが必要。ファイル名に種類・連番が残る |

保存用の32バイト乱数から用途別の鍵を HMAC-SHA-256 で導出します。暗号化は保管中のデータを保護します。稼働中のサーバー、復号鍵、正規の利用者アカウントが侵害されると内容を読まれる可能性があります。本人がダウンロードする原本や検索結果のCSV・ZIPは平文です。検索ZIPのサーバー側一時ファイルは暗号化されますが、HTTP受信時にはプロキシ、WSGI、Bottleが一時領域を使うことがあります。TLS、ディスク・スワップの暗号化、非公開の一時領域、OS権限も設定してください。

## 新規導入

以下は Linux の例です。`python` は仮想環境の実行ファイルです。作業前に専用ユーザーが使用する非公開ディレクトリを作成します。データ・鍵のディレクトリは所有者のみアクセスできるモード700、鍵は600または400とします。WindowsではNTFSアクセス権をサービスアカウントと復旧担当者に限定してください。

```sh
umask 077
python -m pip install -r requirements-production.txt
export DENCHOBOX_DATA=/var/lib/denchobox
export DENCHOBOX_KEY_FILE=/etc/denchobox/production.key
export DENCHOBOX_COOKIE_SECURE=1 DENCHOBOX_DEMO=0 DENCHOBOX_PRODUCTION=1
python manage.py keygen "$DENCHOBOX_KEY_FILE"
python manage.py init
python manage.py verify
```

- `keygen` は新しい絶対パスにのみ書き込みます。鍵はGit・データ・原本・バックアップ・監査保管先から分離します。鍵そのものを環境変数やシェル履歴に書かないでください。別媒体や秘密管理基盤に復旧用コピーを置き、紛失・流出を防ぎます。**鍵を失うとパスワードを再設定しても復号できません。**
- 上記の環境変数をサービス、バックアップと監査のジョブに設定し、[HTTPS・WSGIの構成](install.md)で起動します。`DENCHOBOX_PRODUCTION=1` では鍵なし、Secure Cookie 無効、デモ有効、外部DB、開発サーバーでの起動を拒否します。管理者は初期設定後に二要素認証を登録してください。利用中でもセッションは最長12時間です。
- 本番の管理者操作では、自分のパスワードを確認します。二要素認証の設定開始、ユーザーや権限の変更、設定保存、バックアップ取得、廃棄承認が対象です。再確認の失敗が5回に達すると15分のロックとセッション失効が発生します。
- 鍵ファイルだけを指定した場合にも保存データは暗号化されます。本番運用では必ず本番フラグも有効にします。`config.ini` は暗号化されません。秘密情報を記入せずアクセスを制限してください。

### Windows PowerShell の例

専用の非公開ディレクトリを用意してから実行します。以下のパスは例です。保存先と鍵はプロジェクト外に置き、親フォルダからのアクセス権の継承にも注意してください。すでに鍵がある環境では `keygen` を省略します。

```powershell
$env:DENCHOBOX_PRODUCTION = "1"
$env:DENCHOBOX_DEMO = "0"
$env:DENCHOBOX_COOKIE_SECURE = "1"
$env:DENCHOBOX_DATA = "D:\DenchoBox\data"
$env:DENCHOBOX_KEY_FILE = "C:\DenchoBoxKeys\production.key"
.\.venv\Scripts\python.exe -m pip install -r requirements-production.txt
.\.venv\Scripts\python.exe manage.py keygen $env:DENCHOBOX_KEY_FILE
.\.venv\Scripts\python.exe manage.py init
.\.venv\Scripts\python.exe manage.py verify
.\.venv\Scripts\waitress-serve.exe --listen=127.0.0.1:8080 wsgi:application
```

このポートはHTTPS終端からの転送専用です。サービス化するときは上記の環境変数をサービスにも渡してください。タスクスケジューラからの監査ジョブは同じ設定に加え、たとえば `$env:DENCHOBOX_AUDIT_DIR = "\\nas\audit\denchobox-main"` を設定します。実際にタスクが動くアカウントから共有先へのアクセスとハードリンクを検証してください。

## 既存データの暗号化と鍵の交換

1. Webサービス、取り込み、バックアップ、同期を止めます。旧環境で `verify`、バックアップと復元試験、外部保管済みなら `audit-sync` を実施し、件数を控えます。旧環境が平文の場合はバックアップも平文です。
2. **移行元の設定のまま**、新しい鍵と存在しない移行先を指定します。平文からの移行時は `DENCHOBOX_KEY_FILE` と `DENCHOBOX_PRODUCTION` を未設定にします。鍵交換時は旧鍵を指定したままです。デモDBは本番移行の対象外です。

```sh
python manage.py keygen /etc/denchobox/next.key
python manage.py encrypt-copy /var/lib/denchobox-next --new-key /etc/denchobox/next.key
```

3. コマンドは移行元とコピー先の整合性、全原本を検証してから新しいディレクトリを作成します。元のデータは残ります。既存セッションは引き継ぎません。サーバー側の設定、プラグイン、カスタムテンプレートは別途確認してください。
4. `DENCHOBOX_DATA` を新しい保存先、`DENCHOBOX_KEY_FILE` を新しい鍵に切り替えます。`DENCHOBOX_FILES` は既定の `files/` を使用し、本番フラグを有効にします。`verify` とログイン、原本取得、バックアップ、復元を確認してから利用を再開します。
5. 新しい鍵では新しい外部保管ディレクトリを初期化し、全履歴を同期します。旧鍵はそれで作った過去のバックアップと監査保管物の保存期間中、分離保管します。旧平文の残存データは移行確認後に社内規程に従って管理・廃棄します。新しい書き込みがあった後の単純な切り戻しは、その変更の消失につながります。

## 監査ログを別サーバー・NASへ保管する

外部ストレージをOS側で安全にマウントします。DBを置いている端末とは異なる管理権限で、保管済みファイルの変更・削除を制限し、変更不能なスナップショットやオブジェクトロックを併用してください。アプリだけではストレージ管理者の操作を阻止できません。

1. データ・原本・公開領域外に、読み書きとハードリンクによる新規公開ができる**空の専用ディレクトリ**を用意します。Webサービスにマウントの書込権限は不要です。同期ジョブには保存用鍵、DB読取、データ直下の受領記録への書込、保管先への読取・新規作成・一時ファイル削除の権限が必要です。
2. 初回のみ `audit-init` を実行します。マウントが外れた際に誤ってローカルへ書かないよう、同期は初期化済みの識別ファイルを要求します。

```sh
export DENCHOBOX_AUDIT_DIR=/mnt/audit/denchobox-main
python manage.py audit-init
python manage.py audit-sync
python manage.py audit-verify
python manage.py audit-status --max-age 15
```

3. `audit-sync` はDB内のハッシュチェーンを検証し、既存の保管ファイルを復号してDBと照合します。差分を最大500行ずつ暗号化し、上書きせず追記して読み戻します。成功時の受領記録はデータ直下の `.audit-state.dbxa` です。同期が途切れてもDB上の行は残り、次回は確認済みの範囲に続いて再開します。完了した同期の受領記録と比較し、外部ファイル末尾の消失も検出します。
4. `audit-verify` は照合のみ行い、未保管行、欠落、改ざん、DBの巻き戻し、接続障害で非ゼロ終了します。稼働中は同期直後にも新しい行が増えるため、未保管行だけなら再同期します。内容不一致の場合は新規初期化せず、双方のデータを保全し調査します。
5. `audit-status --max-age 15` は外部へ接続せず、最後の成功記録の認証、15分以内の更新、保管時点の連番・ハッシュとDBの一致を確認します。異常時は非ゼロで終了します。管理画面にも直近の成功時刻と同期後の追加件数を表示します。外部保管物そのものの確認には `audit-verify` を使います。
6. 保管済みファイルの調査には、対応する鍵と保管先を指定して次のように実行します。DBが失われていても取り出せます。出力は機密情報を含む平文 JSON Lines です。実際のファイル名に置き換え、非公開の新規ファイルを指定します。

```sh
python manage.py audit-export oplog-00000000000000000001-00000000000000000005.dbxa /secure/review.jsonl
```

### 定期実行

サービスと同じ環境変数に加え、同期ジョブには `DENCHOBOX_AUDIT_DIR` を設定します。Linuxのcronで、環境設定済みの専用ユーザーが実行する例です。`/run/denchobox` は専用の書込可能なディレクトリです。Windowsではタスクスケジューラで同じ引数・作業フォルダを指定してください。

```cron
*/5 * * * * cd /opt/denchobox && flock -n /run/denchobox/audit.lock .venv/bin/python manage.py audit-sync
*/10 * * * * cd /opt/denchobox && .venv/bin/python manage.py audit-status --max-age 15
10 2 * * * cd /opt/denchobox && .venv/bin/python manage.py verify
30 2 * * * cd /opt/denchobox && .venv/bin/python manage.py backup /mnt/backups/denchobox --keep 30
```

バックアップ先は事前に用意した専用ディレクトリを使用します。本番では指定先のディレクトリが消えた場合に自動作成しません。マウントポイント自体が残る場合はジョブの開始前にOS側でもマウント元を照合してください。鍵交換後は古いバックアップと保存先を分け、世代削除の対象を分離します。

ジョブが実行されていない場合も検知できるよう、終了コード、最終成功時刻、容量、マウント状態を外部で監視します。同時実行を避けてください。全履歴を照合するため件数に応じて所要時間を測定します。同期前の新しい行は外部には残らず、最後の同期後のDB消失やホスト全体の侵害は防げません。[外部の控え](operation.md#checkpoint)も別の権限で保管します。

## バックアップの検査と復元訓練

暗号化モードのCLIバックアップは作成後、世代削除よりも前に読み戻し検査を行います。保存済みのファイルは `python manage.py verify-backup /mnt/backups/denchobox/denchobox_backup_XXXXXXXX.dbx` で本番DBを置き換えずに検査できます。隔離作業用ディレクトリで内部アーカイブとDB・原本を展開するため、バックアップ容量のおおむね2倍以上の空きとアクセス制限を一時領域に用意します。Web画面からダウンロードしたファイルにも実行してください。

Webサービスとジョブを止めた隔離環境で、作成時の鍵、空の新規保存先、既定の `files/` を指定します。実運用の外部保管先に書き込まないでください。信頼できるバックアップと、取得時に別途保存したチェックサムを利用します。

```sh
export DENCHOBOX_DATA=/var/lib/denchobox-restore-test
python manage.py restore /mnt/backups/denchobox/denchobox_backup_XXXXXXXX.dbx
python manage.py verify
```

復元前に暗号化ストリームの終端までの認証、DB構造、履歴、操作ログ、各原本を検査します。既存の環境を置換する場合のみ、[退避手順](operation.md)に従って `--force` を使用します。復元時点以降の監査ファイルが保管先にあれば履歴が分岐するため、旧保管物を上書きせず、差分を調査・記録して新しい保管先で同期を開始します。旧受領記録は調査用に保全してください。既存DBとバックアップの鍵が異なる場合や既存DBが読めない場合は、空の保存先で復旧します。
