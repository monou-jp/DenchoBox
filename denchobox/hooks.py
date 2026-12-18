"""拡張ポイント（フック）。

plugins/ 以下に Python ファイルを置き、data/config.ini の [custom] plugins= に名前を書くと読み込まれる。
プラグイン側では次のように登録する::

    from denchobox import hooks

    @hooks.on("record_confirmed")
    def notify(record, user):
        ...

主なフック名（引数）
- suggest(out: dict, filename, text)             自動入力候補を追加・修正する
- file_stored(file_version, user)                原本保存直後（タイムスタンプ付与など）
- record_confirmed(record, user)                 取引情報の確定直後
- record_updated(record, before, after, user)    訂正の直後
- export_columns(columns: list)                  一覧CSVの列を追加する（(見出し, 関数) のタプル）
- check_invoice_no(invoice_no) -> dict|None      登録番号の確認（Tチェック連携用）
- nav_items(items: list, user)                   メニューにリンクを足す
- register_routes(app)                           独自の画面・APIを追加する
"""
import importlib.util
import logging
import sys
from typing import Callable, Dict, List

log = logging.getLogger("denchobox.hooks")
_handlers: Dict[str, List[Callable]] = {}
# タイムスタンプ提供者（総務大臣認定の時刻認証業務と連携するプラグインが設定する）
timestamp_provider = None


def on(name):
    def deco(fn):
        _handlers.setdefault(name, []).append(fn)
        return fn
    return deco


def call(name, *args, **kwargs):
    results = []
    for fn in _handlers.get(name, []):
        try:
            results.append(fn(*args, **kwargs))
        except Exception:  # プラグインの失敗で本体の保存処理を止めない
            log.exception("hook %s failed in %s", name, fn)
    return results


def first(name, *args, **kwargs):
    for r in call(name, *args, **kwargs):
        if r is not None:
            return r
    return None


def set_timestamp_provider(provider):
    """provider は .stamp(sha256_hex) -> (token_str, datetime) と .verify(sha256_hex, token) -> bool を持つ"""
    global timestamp_provider
    timestamp_provider = provider


def load_plugins(plugins_dir, names):
    for name in names:
        path = plugins_dir / f"{name}.py"
        if not path.exists():
            log.warning("plugin not found: %s", path)
            continue
        spec = importlib.util.spec_from_file_location(f"denchobox_plugins.{name}", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        log.info("plugin loaded: %s", name)


def reset():
    global timestamp_provider
    _handlers.clear()
    timestamp_provider = None
