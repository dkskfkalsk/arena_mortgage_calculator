# -*- coding: utf-8 -*-
"""POST /api/calculate — 정리문과 요청사항으로 저축·캐피탈 또는 대부 한도를 산출한다."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.http_handler import CalcHandler


class handler(CalcHandler):
    action = "calculate"
