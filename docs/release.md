# GitHub 公開前チェックリスト

対象リポジトリは [monou-jp/DenchoBox](https://github.com/monou-jp/DenchoBox)、既定ブランチは `main` を想定しています。

## 公開物の確認

- [ ] [NOTICE](../NOTICE) と [CLA](../CLA.md) の「門王」が正式な権利主体を正しく表すか確認する。旧MIT版の公開歴、全寄稿者・外注先・所属先からの許諾範囲、[同梱物の権利](../THIRD_PARTY.md)を確認する。既に付与したライセンスや第三者の権利は変更できない。個別契約・同意書の文言は専門家と確認する。
- [ ] 実データを含む作業ディレクトリをそのまま圧縮しない。`git status --short --ignored`、`git ls-files`、`git diff --cached --stat` と実際の差分を確認する。既に追跡中のファイルや過去の履歴は `.gitignore` の対象外。全履歴の秘密情報検査を行い、漏えいした可能性のある鍵は交換する。
- [ ] 追加した保存先、プラグイン、画像、添付、バックアップ、ログ、設定に実情報がないことを確認する。`config.ini.example` のみを配布する。
- [ ] 空の環境で [README](../README.md) を試し、`python -m pytest -q` と `python -m pip check` を実行する。`python -m pip install pip-audit` 後に `python -m pip_audit -r requirements-production.txt` で確認する。同梱JS・フォントは別に更新履歴、脆弱性、配布条件を確認する。
- [ ] デモ専用環境で登録、全権限、バックアップ、別の保存先への復元、`verify` を試す。古い画面例・[要件対応表](requirements_table.md)の未確認箇所を再確認する。制度対応や認証取得を断定しない。

## GitHub 側の設定

- [ ] 公開前にリポジトリ所有者と公開範囲を確認する。公開後に[非公開の脆弱性報告](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting/configure-for-a-repository)を有効化し、[連絡先](../SECURITY.md)の動作を確認する。秘密情報スキャンとプッシュ保護、Dependabotアラートを設定する。
- [ ] `main` に直接プッシュできないようルールを設定し、レビューと `consent` および各OSのテストを必須にする。ワークフローを変更するPRは特に慎重に確認する。`pull_request_target` の同意チェックではPRのコードを取得・実行しない。
- [ ] チェック済みのPR本文だけで本人性や権利を判断しない。メンテナーが本人の意思、共同著作者、法人の許可、第三者ライセンスを確認し、[参加方法](../CONTRIBUTING.md)に沿って記録する。自動更新PRにも同じ確認が必要。
- [ ] タグとその版の対応ソースを取得できるURLを確認し、公開物に `LICENSE`、`NOTICE`、`LICENSES/`、同梱ライブラリのライセンス類を含める。
