"""WSGI サーバ（gunicorn / waitress / mod_wsgi 等）用の入口。

例: waitress-serve --listen=127.0.0.1:8080 wsgi:application
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if (HERE / "lib").exists():
    sys.path.insert(0, str(HERE / "lib"))

from denchobox.app import create_app  # noqa: E402

application = create_app()
