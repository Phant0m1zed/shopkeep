import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(BASE, "config", "rules.json"), encoding="utf-8") as f:
    RULES = json.load(f)
RULES["_base"] = BASE
