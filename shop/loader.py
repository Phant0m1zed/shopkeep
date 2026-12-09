"""Load catalog / stock / customers / daily prices from input files (nothing hardcoded)."""
import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone

from . import db
from .rules import RULES


def _num(s):
    m = re.search(r"[-+]?\d[\d,]*\.?\d*", str(s or ""))
    return float(m.group(0).replace(",", "")) if m else None


def _col(row, *names):
    low = {k.strip().lower(): v for k, v in row.items() if k}
    for n in names:
        for k, v in low.items():
            if k == n or k.startswith(n):
                return (v or "").strip()
    return ""


def parse_bulk_rule(text):
    """'10+ kg: Rs 300/kg' -> (10, 300, None); 'None (Rs 30/egg)' -> (None, None, 30)."""
    t = (text or "").strip()
    bulk_min = bulk_price = piece_price = None
    m = re.search(r"(\d+(?:\.\d+)?)\s*\+\s*[a-zA-Z]*\s*:\s*Rs\.?\s*([\d,\.]+)", t)
    if m:
        bulk_min, bulk_price = float(m.group(1)), float(m.group(2).replace(",", ""))
    m = re.search(r"Rs\.?\s*([\d,\.]+)\s*/\s*(egg|piece|pc|anda)", t, re.I)
    if m:
        piece_price = float(m.group(1).replace(",", ""))
    return bulk_min, bulk_price, piece_price


def load_catalog(text):
    rows = list(csv.DictReader(io.StringIO(text)))
    with db.conn() as c:
        for r in rows:
            sku = _col(r, "sku")
            if not sku:
                continue
            bmin, bprice, pprice = parse_bulk_rule(_col(r, "bulk"))
            aliases = [a.strip().lower() for a in re.split(r"[,;/]", _col(r, "alias")) if a.strip()]
            from .engine import norm_unit
            raw_unit = _col(r, "unit").lower().strip()
            unit = norm_unit(raw_unit) or raw_unit.rstrip("s") or "pack"
            if unit == "g":
                unit = "kg"
            stock = _num(_col(r, "stock")) or 0
            # optional columns: "Full"/"Capacity"/"Max" and "Reorder"/"Min"; full defaults to the loaded stock
            full = _num(_col(r, "full", "capacity", "max")) or stock
            reorder = _num(_col(r, "reorder", "min"))
            c.execute("""INSERT INTO products (sku,name,aliases,unit,price,bulk_rule,bulk_min,bulk_price,piece_price,stock,
                                               full_level,reorder_level,updated_at)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                         ON CONFLICT (sku) DO UPDATE SET name=EXCLUDED.name, aliases=EXCLUDED.aliases, unit=EXCLUDED.unit,
                           price=EXCLUDED.price, bulk_rule=EXCLUDED.bulk_rule, bulk_min=EXCLUDED.bulk_min,
                           bulk_price=EXCLUDED.bulk_price, piece_price=EXCLUDED.piece_price, stock=EXCLUDED.stock,
                           full_level=EXCLUDED.full_level, reorder_level=EXCLUDED.reorder_level, updated_at=now()""",
                      (sku, _col(r, "item", "name"), aliases, unit, _num(_col(r, "price")) or 0,
                       _col(r, "bulk"), bmin, bprice, pprice, stock, full, reorder))
    return len(rows)


def load_daily_prices(text):
    n = 0
    with db.conn() as c:
        for r in csv.DictReader(io.StringIO(text)):
            sku, price = _col(r, "sku"), _num(_col(r, "price"))
            if sku and price is not None:
                c.execute("""INSERT INTO daily_prices (sku, day, price) VALUES (%s, CURRENT_DATE, %s)
                             ON CONFLICT (sku, day) DO UPDATE SET price=EXCLUDED.price""", (sku, price))
                n += 1
    return n


def _get(d, *names, default=None):
    low = {re.sub(r"[^a-z]", "", str(k).lower()): v for k, v in d.items()}
    for n in names:
        v = low.get(re.sub(r"[^a-z]", "", n.lower()))
        if v not in (None, ""):
            return v
    return default


def _resolve_sku(c, it):
    sku = _get(it, "sku")
    if sku and c.execute("SELECT 1 FROM products WHERE sku=%s", (sku,)).fetchone():
        return sku
    name = str(_get(it, "item", "name", "sku", default="")).lower()
    best, score = None, 0
    from rapidfuzz import fuzz
    for p in c.execute("SELECT sku, name, aliases FROM products").fetchall():
        s = max([fuzz.token_set_ratio(name, p["name"].lower())] + [fuzz.ratio(name, a) for a in p["aliases"]])
        if s > score:
            best, score = p["sku"], s
    return best if score >= 70 else None


def load_customers(text):
    text = text.strip()
    if text.startswith("[") or text.startswith("{"):
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("customers") or list(data.values())
    else:  # CSV: Name, Phone, Type, Credit Limit, Balance
        data = list(csv.DictReader(io.StringIO(text)))
    norm = []
    for cu in data:
        orders = _get(cu, "orders", "past_orders", "history", default=[]) or []
        if isinstance(orders, dict):
            orders = [orders]
        lo = _get(cu, "last_order")
        if lo:
            orders = orders + ([lo] if isinstance(lo, dict) else [{"items": lo}])
        norm.append({"name": _get(cu, "name", "customer"), "phone": str(_get(cu, "phone", "number", "mobile", default="")),
                     "type": str(_get(cu, "type", "customer_type", default="household")).lower().split()[0],
                     "credit_limit": _num(_get(cu, "credit_limit", "creditlimit", "limit", default=0)) or 0,
                     "balance": _num(_get(cu, "balance", "current_balance", "credit_balance", default=0)) or 0,
                     "orders": [{"days_ago": int(_num(_get(o, "days_ago", default=0)) or 0),
                                 "items": [{"sku": i.get("sku"), "item": _get(i, "item", "name"),
                                            "quantity": _num(_get(i, "quantity", "qty", default=1)) or 1}
                                           for i in (_get(o, "items", default=[]) or []) if isinstance(i, dict)]}
                                for o in orders if isinstance(o, dict)]})
    data = norm
    now = datetime.now(timezone.utc)
    with db.conn() as c:
        for cu in data:
            phone = norm_phone(cu["phone"])
            has_hist = bool(cu.get("orders"))
            c.execute("""INSERT INTO customers (phone,name,type,credit_limit,balance,is_new)
                         VALUES (%s,%s,%s,%s,%s,%s)
                         ON CONFLICT (phone) DO UPDATE SET name=EXCLUDED.name, type=EXCLUDED.type,
                         credit_limit=EXCLUDED.credit_limit, balance=EXCLUDED.balance, is_new=EXCLUDED.is_new""",
                      (phone, cu.get("name"), cu.get("type", "household"), cu.get("credit_limit", 0),
                       cu.get("balance", 0), not has_hist))
            for o in cu.get("orders", []):
                when = now - timedelta(days=o.get("days_ago", 0))
                lines = []
                total = 0
                for it in o["items"]:
                    it["sku"] = _resolve_sku(c, it)
                    if not it["sku"]:
                        continue
                    p = c.execute("SELECT * FROM products WHERE sku=%s", (it["sku"],)).fetchone()
                    price = float(p["price"]) if p else 0
                    amt = price * it["quantity"]
                    total += amt
                    lines.append({"sku": it["sku"], "name": p["name"] if p else it["sku"], "qty": it["quantity"],
                                  "unit": p["unit"] if p else "", "unit_price": price, "amount": amt,
                                  "display": f"{it['quantity']:g} {p['unit'] if p else ''}".strip(), "sell_as": "unit"})
                c.execute("""INSERT INTO orders (phone,status,version,lines,total,payment,history,created_at,updated_at)
                             VALUES (%s,'delivered',1,%s,%s,'credit',true,%s,%s)""",
                          (phone, db.J(lines), total, when, when))
    return len(data)


def norm_phone(p):
    digits = re.sub(r"\D", "", p or "")
    if digits.startswith("0") and len(digits) == 11:
        digits = "92" + digits[1:]
    if len(digits) == 12 and digits.startswith("92"):
        return f"+{digits[:2]}-{digits[2:5]}-{digits[5:]}"
    return "+" + digits if digits else (p or "unknown")


def reset_and_load(catalog, customers, prices=None):
    with db.conn() as c:
        c.execute("TRUNCATE " + ",".join(db.TABLES) + " RESTART IDENTITY")
    out = {"catalog": load_catalog(catalog), "customers": load_customers(customers)}
    if prices:
        out["daily_prices"] = load_daily_prices(prices)
    return out


def load_default_files():
    base = RULES["_base"]
    rd = lambda n: open(f"{base}/data/{n}", encoding="utf-8").read()
    return reset_and_load(rd("catalog.csv"), rd("customers.json"), rd("daily_prices.csv"))
