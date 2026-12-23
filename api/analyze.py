# -*- coding: utf-8 -*-
"""POST /api/analyze — 등기부 PDF와 고객 내용으로 1차 정리문을 만든다."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.http_handler import CalcHandler


class handler(CalcHandler):
    action = "analyze"
