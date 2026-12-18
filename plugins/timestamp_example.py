"""タイムスタンプ連携プラグインのひな形（そのままでは動きません）。

電子取引データの真実性の確保は、DenchoBox 標準の「訂正削除の履歴が残るシステム」で行います。
タイムスタンプは必須ではありませんが、取引先から受け取ったデータに「受領後速やかに」
総務大臣認定の時刻認証業務によるタイムスタンプを付けたい場合は、このプラグインを実装して有効にします。

有効化: data/config.ini
    [custom]
    plugins = timestamp_example

実装のポイント
- stamp(): 原本の SHA-256 を時刻認証業務（RFC 3161 TSA）に送り、タイムスタンプトークンを受け取る
- verify(): トークンと SHA-256 を照合し、改変されていないことを確認する
- 認定事業者ごとに API・認証方法・料金が異なるため、契約先に合わせて実装する（門王で実装代行可）
- 一括検証（指定期間に付与したタイムスタンプをまとめて検証）の画面は、要件に応じて register_routes で追加する
"""
import base64
import datetime as dt

from denchobox import hooks, services


class ExampleTSA:
    endpoint = "https://tsa.example.jp/rfc3161"   # 契約した認定時刻認証業務の URL に置き換える

    def stamp(self, sha256_hex: str):
        raise NotImplementedError("契約先の時刻認証業務に合わせて実装してください")
        # 例（rfc3161ng 等のライブラリを使う場合）:
        # tsr = rfc3161ng.RemoteTimestamper(self.endpoint, hashname="sha256", certificate=...)
        # token = tsr.timestamp(digest=bytes.fromhex(sha256_hex))
        # return base64.b64encode(token).decode(), dt.datetime.now()

    def verify(self, sha256_hex: str, token: str) -> bool:
        raise NotImplementedError


hooks.set_timestamp_provider(ExampleTSA())


@hooks.on("file_stored")
def stamp_on_upload(file_version, user):
    """原本を保存した直後に自動でタイムスタンプを付ける（失敗しても保存は止めない）"""
    try:
        services.apply_timestamp(file_version, user)
    except NotImplementedError:
        pass
