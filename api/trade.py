# -*- coding: utf-8 -*-
"""POST /api/trade — 1차 정리문에 실거래가 한 줄을 채운다."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.http_handler import CalcHandler


class handler(CalcHandler):
    action = "trade"
