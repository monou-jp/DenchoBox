#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""レンタルサーバ（CGI）用の入口。詳しくは docs/install.md の「レンタルサーバ」を参照。"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if (HERE / "lib").exists():
    sys.path.insert(0, str(HERE / "lib"))

from wsgiref.handlers import CGIHandler  # noqa: E402

from denchobox.app import create_app  # noqa: E402

CGIHandler().run(create_app())
