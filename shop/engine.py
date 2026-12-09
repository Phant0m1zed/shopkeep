"""Deterministic code: units, matching, pricing, stock, credit, risk, ledger. No LLM here."""
import re
import uuid
from datetime import date, timedelta

from rapidfuzz import fuzz

from . import db
from .rules import RULES

# ---------------------------------------------------------------- units

def _to_float(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def parse_quantity(raw, llm_qty=None):
    """Quantity words -> number. 'dedh' = 1.5 (brief); digits parsed; else LLM's numeric value."""
    if raw is None or str(raw).strip() == "":
        return _to_float(llm_qty)
    words = RULES["number_words"]
    total, found = 1.0, False
    for tok in re.findall(r"[a-zA-Z]+|\d+(?:\.\d+)?", str(raw).lower()):
        if re.match(r"\d", tok):
            total *= float(tok); found = True
        elif tok in words and tok != "darjan":
            total *= words[tok]; found = True
    return total if found else _to_float(llm_qty)


def norm_unit(u):
    if not u:
        return None
    u = str(u).strip().lower().rstrip(".")
    return RULES["unit_words"].get(u) or RULES["unit_words"].get(u.rstrip("s")) or u


def to_catalog_unit(product, qty, unit):
    """Return (qty_in_catalog_unit, sell_as, pieces) or None when the unit is missing/incompatible.
    paao = 250 g (brief); darjan/dozen = 12 (brief)."""
    pu = product["unit"]
    dozen = RULES["dozen_size"]
    if qty is None:
        return None
    if unit is None:
        return None
    if unit == pu:
        return (qty, "unit", None)
    if pu == "kg":
        if unit == "g":
            return (qty / 1000.0, "unit", None)
        if unit == "paao":
            return (qty * RULES["paao_grams"] / 1000.0, "unit", None)
    if pu == "dozen":
        if unit == "piece":
            return (qty / dozen, "piece", qty)
    if pu == "piece" and unit == "dozen":
        return (qty * dozen, "unit", None)
    return None


def fmt_qty(q):
    q = float(q)
    return str(int(q)) if q == int(q) else f"{q:g}"


def display_qty(line):
    if line.get("sell_as") == "piece":
        return f"{fmt_qty(line['pieces'])} pcs"
    return f"{fmt_qty(line['qty'])} {line['unit']}"

# ---------------------------------------------------------------- catalog / pricing

def products(c=None):
    sql = """SELECT p.*, dp.price AS daily_price FROM products p
             LEFT JOIN daily_prices dp ON dp.sku=p.sku AND dp.day=CURRENT_DATE ORDER BY p.sku"""
    rows = c.execute(sql).fetchall() if c else db.q(sql)
    for r in rows:
        for k in ("price", "bulk_min", "bulk_price", "piece_price", "stock", "daily_price", "full_level", "reorder_level"):
            r[k] = float(r[k]) if r[k] is not None else None
        r["today_price"] = r["daily_price"] if r["daily_price"] is not None else r["price"]
        r["reorder"] = reorder_level(r)
        r["full"] = max(r["full_level"] or 0, r["stock"], r["reorder"] * 2, 1)
    return rows


def product(sku, c=None):
    return next((p for p in products(c) if p["sku"] == sku), None)


def price_line(p, qty, sell_as="unit", pieces=None):
    """Exact price for one line: daily price, bulk rule, per-piece rule."""
    if sell_as == "piece" and p.get("piece_price"):
        unit_price = p["piece_price"]
        amount = round(pieces * unit_price, 2)
        rule = f"Rs {fmt_qty(unit_price)}/piece"
    else:
        unit_price = p["today_price"]
        rule = "daily price" if p.get("daily_price") is not None else "list price"
        if p.get("bulk_min") and qty >= p["bulk_min"] and p.get("bulk_price") is not None:
            unit_price = min(unit_price, p["bulk_price"])
            rule = f"bulk {fmt_qty(p['bulk_min'])}+ {p['unit']}"
        amount = round(qty * unit_price, 2)
    return unit_price, amount, rule


def make_line(p, qty, sell_as="unit", pieces=None, **extra):
    unit_price, amount, rule = price_line(p, qty, sell_as, pieces)
    line = {"id": uuid.uuid4().hex[:8], "sku": p["sku"], "name": p["name"], "qty": round(qty, 4),
            "unit": p["unit"], "sell_as": sell_as, "pieces": pieces, "unit_price": unit_price,
            "amount": amount, "price_rule": rule}
    line.update(extra)
    line["display"] = display_qty(line)
    return line


def reprice(line, p):
    unit_price, amount, rule = price_line(p, line["qty"], line.get("sell_as", "unit"), line.get("pieces"))
    line.update(unit_price=unit_price, amount=amount, price_rule=rule, display=display_qty(line))
    return line


def order_total(lines):
    return round(sum(l["amount"] for l in lines if not l.get("removed")), 2)

# ---------------------------------------------------------------- customer memory

def history(phone, c=None):
    sql = """SELECT * FROM orders WHERE phone=%s AND status IN ('new','packed','delivered')
             ORDER BY created_at DESC"""
    return c.execute(sql, (phone,)).fetchall() if c else db.q(sql, (phone,))


def last_order(phone, c=None):
    h = history(phone, c)
    return h[0] if h else None


def sku_counts(phone, c=None):
    counts = {}
    for o in history(phone, c):
        for l in o["lines"]:
            if not l.get("removed"):
                counts[l["sku"]] = counts.get(l["sku"], 0) + 1
    return counts

# ---------------------------------------------------------------- matching

def _terms(*parts):
    out = []
    for p in parts:
        if p:
            s = str(p).lower()
            out.append(s)
            out.extend(w for w in re.findall(r"[a-z']+", s) if len(w) > 2)
    return list(dict.fromkeys(out))


def correction_for(phrase, phone, c=None):
    if not phrase:
        return None
    sql = """SELECT sku FROM corrections WHERE phrase=%s AND (phone=%s OR phone IS NULL)
             ORDER BY (phone IS NULL), id DESC LIMIT 1"""
    args = (phrase.strip().lower(), phone)
    r = c.execute(sql, args).fetchone() if c else db.one(sql, args)
    return r["sku"] if r else None


def match(item, item_en, brand, phone, qty=1.0, c=None):
    """Fuzzy + semantic (LLM English gloss) matching, ranked by history.
    Returns {status: ok|ambiguous|none, sku, candidates, reason}."""
    prods = products(c)
    corr = correction_for(item, phone, c)
    if corr and any(p["sku"] == corr for p in prods):
        return {"status": "ok", "sku": corr, "candidates": [corr], "reason": "owner correction (learned)"}

    alias_owner = {}
    for p in prods:
        for a in p["aliases"]:
            alias_owner.setdefault(a, set()).add(p["sku"])

    terms = _terms(item, item_en, brand)
    phrases = [str(x).lower() for x in (item, item_en, brand) if x and str(x).lower() not in ("null", "none")]
    scored = []
    for p in prods:
        best, specific = 0, False
        for t in terms:  # aliases are curated -> any word/phrase may hit them
            for n in p["aliases"]:
                s = fuzz.ratio(t, n)
                if s > best:
                    best = s
                if s >= 85 and len(alias_owner.get(n, ())) == 1:
                    specific = True
        # product name: only if EVERY word of a phrase is in the name ('tarang tea' yes, 'tea leaves' / 'chai patti' no)
        name_words = re.findall(r"[a-z']+", p["name"].lower())
        for ph in phrases:
            words = [w for w in re.findall(r"[a-z']+", ph) if len(w) > 2]
            if words and all(max(fuzz.ratio(w, nw) for nw in name_words) >= 85 for w in words):
                best = max(best, 90)
        if best >= 80:
            scored.append({"sku": p["sku"], "score": best, "specific": specific, "p": p})
    if not scored:
        return {"status": "none", "sku": None, "candidates": [], "reason": "no catalog match"}

    brand_missing = None
    if brand and str(brand).strip().lower() not in ("null", "none", ""):
        b = [s for s in scored if max(fuzz.partial_ratio(str(brand).lower(), n) for n in s["p"]["aliases"] + [s["p"]["name"].lower()]) >= 85]
        if b:
            scored = b
        else:
            brand_missing = str(brand)
    spec = [s for s in scored if s["specific"]]
    if spec:
        scored = spec
    if brand_missing:
        return {"status": "ambiguous", "sku": None, "candidates": [s["sku"] for s in scored],
                "reason": f"brand '{brand_missing}' not in catalog", "brand_missing": brand_missing}
    top = max(s["score"] for s in scored)
    scored = [s for s in scored if s["score"] >= top - 10]
    if len(scored) == 1:
        return {"status": "ok", "sku": scored[0]["sku"], "candidates": [scored[0]["sku"]], "reason": "unique match"}

    counts = sku_counts(phone, c)
    hist = sorted([s for s in scored if counts.get(s["sku"])], key=lambda s: -counts[s["sku"]])
    if hist:
        return {"status": "ok", "sku": hist[0]["sku"], "candidates": [s["sku"] for s in scored],
                "reason": f"ranked by purchase history ({counts[hist[0]['sku']]}x)"}
    prices = {price_line(s["p"], qty)[0] for s in scored}
    if len(prices) == 1:
        best = max(scored, key=lambda s: s["p"]["stock"])
        return {"status": "ok", "sku": best["sku"], "candidates": [s["sku"] for s in scored],
                "reason": "same price for all options - no need to ask"}
    return {"status": "ambiguous", "sku": None, "candidates": [s["sku"] for s in scored],
            "reason": "options differ in price"}


def substitutes(p, qty, c=None):
    """In-stock products sharing a generic alias (e.g. doodh), with exact price difference."""
    out = []
    for o in products(c):
        if o["sku"] == p["sku"] or o["unit"] != p["unit"]:
            continue
        if set(o["aliases"]) & set(p["aliases"]) and o["stock"] >= qty:
            diff = round(price_line(o, qty)[0] - price_line(p, qty)[0], 2)
            out.append({"sku": o["sku"], "name": o["name"], "diff": diff, "unit_price": price_line(o, qty)[0]})
    return sorted(out, key=lambda s: abs(s["diff"]))

# ---------------------------------------------------------------- risk

def sanity(unit, qty, customer):
    """Unrealistic household quantity in the unit the customer used (kg / pack / dozen / piece)."""
    if customer and customer.get("type") == "wholesale":
        return None
    limit = RULES["household_max_qty"].get(unit)
    if limit and qty > limit:
        # likely an extra zero or two typed: 500 -> 5, 120 -> 12
        for cand in (qty / 100.0, qty / 10.0, qty / 1000.0):
            if 1 <= cand <= limit:
                return round(cand, 2)
        return float(limit)
    return None


def reorder_level(p):
    """Per-product reorder level (catalog/owner) or the rules.json default for its unit."""
    if p.get("reorder_level") is not None:
        return float(p["reorder_level"])
    return float(RULES["low_stock_threshold"].get(p["unit"], 0))


def low_stock(p):
    if p["stock"] <= 0:
        return "out"
    return "low" if p["stock"] <= reorder_level(p) else None


def sold_today():
    """Net quantity sold today per SKU, from stock movements caused by orders (edits/cancels included)."""
    rows = db.q("""SELECT sku, -SUM(delta) AS sold FROM stock_moves
                   WHERE order_id IS NOT NULL AND created_at::date = CURRENT_DATE GROUP BY sku""")
    return {r["sku"]: max(0.0, float(r["sold"] or 0)) for r in rows}

# ---------------------------------------------------------------- stock & ledger (inside a txn)

def apply_stock(c, order_id, lines, sign, reason):
    for l in lines:
        if l.get("removed"):
            continue
        delta = -sign * l["qty"]
        c.execute("UPDATE products SET stock=stock+%s, updated_at=now() WHERE sku=%s", (delta, l["sku"]))
        c.execute("INSERT INTO stock_moves (sku,delta,reason,order_id) VALUES (%s,%s,%s,%s)",
                  (l["sku"], delta, reason, order_id))


def stock_delta(c, order_id, old_lines, new_lines, reason):
    old = {}
    for l in old_lines:
        if not l.get("removed"):
            old[l["sku"]] = old.get(l["sku"], 0) + l["qty"]
    new = {}
    for l in new_lines:
        if not l.get("removed"):
            new[l["sku"]] = new.get(l["sku"], 0) + l["qty"]
    for sku in set(old) | set(new):
        d = old.get(sku, 0) - new.get(sku, 0)
        if abs(d) > 1e-9:
            c.execute("UPDATE products SET stock=stock+%s, updated_at=now() WHERE sku=%s", (d, sku))
            c.execute("INSERT INTO stock_moves (sku,delta,reason,order_id) VALUES (%s,%s,%s,%s)", (sku, d, reason, order_id))


def ledger_entry(c, phone, order_id, kind, payment, amount, note=""):
    bal = None
    if payment == "credit":
        r = c.execute("UPDATE customers SET balance=balance+%s WHERE phone=%s RETURNING balance", (amount, phone)).fetchone()
        bal = float(r["balance"]) if r else None
    c.execute("""INSERT INTO ledger (phone,order_id,kind,payment,amount,balance_after,note)
                 VALUES (%s,%s,%s,%s,%s,%s,%s)""", (phone, order_id, kind, payment, amount, bal, note))


def delivery_label(d):
    if d in (None, "", "today"):
        return date.today().isoformat()
    if d == "tomorrow":
        return (date.today() + timedelta(days=1)).isoformat()
    return d
