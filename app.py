import csv
import io
import subprocess
import json
import os
import time
import uuid
from datetime import date

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

from flask import Flask, Response, jsonify, render_template, request, send_file  # noqa: E402

from shop import bot, db, engine as E, invoice, loader, report, verify, whatsapp  # noqa: E402
from shop.rules import BASE  # noqa: E402

app = Flask(__name__)
UPLOADS = os.path.join(BASE, "uploads")
os.makedirs(UPLOADS, exist_ok=True)
UI_ONLY = os.getenv("UI_ONLY", "").lower() in {"1", "true", "yes"}
if UI_ONLY:
    app.logger.warning("UI_ONLY is enabled; skipping database initialization and sample loading.")
else:
    db.init()
    if not db.one("SELECT 1 AS x FROM products LIMIT 1"):
        loader.load_default_files()


def J(rows):
    return jsonify(db.jsonable(rows))


@app.get("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------- customer side (WhatsApp stream)
GEMINI_AUDIO = {"audio/wav", "audio/mp3", "audio/mpeg", "audio/aiff", "audio/aac", "audio/ogg", "audio/flac"}


def to_mp3(data, mime):
    """Browser recordings (webm) and WhatsApp/phone formats (m4a, amr, opus) -> mp3 for Gemini."""
    try:
        r = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "mp3", "pipe:1"],
                           input=data, capture_output=True, timeout=30)
        if r.returncode == 0 and r.stdout:
            return r.stdout, "audio/mp3"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return data, mime


@app.post("/api/message")
def message():
    js = request.get_json(silent=True) or {}
    phone = (request.form.get("phone") or js.get("phone") or "").strip()
    text = (request.form.get("text") or js.get("text") or "").strip()
    if not phone:
        return jsonify({"error": "phone required"}), 400
    f = request.files.get("file")
    if f:
        data = f.read()
        mime = f.mimetype or "application/octet-stream"
        ext = os.path.splitext(f.filename or "")[1] or (".webm" if mime.startswith("audio") else ".jpg")
        name = f"{int(time.time())}_{uuid.uuid4().hex[:6]}{ext}"
        with open(os.path.join(UPLOADS, name), "wb") as fh:
            fh.write(data)
        kind = "voice" if mime.startswith("audio") or ext in (".ogg", ".opus", ".mp3", ".m4a", ".wav", ".webm") else "photo"
        if kind == "voice" and not mime.startswith("audio"):
            mime = {".ogg": "audio/ogg", ".opus": "audio/ogg", ".mp3": "audio/mp3", ".m4a": "audio/mp4",
                    ".wav": "audio/wav", ".webm": "audio/webm"}.get(ext, "audio/ogg")
        if mime == "video/webm":
            mime = "audio/webm"
        if kind == "voice" and mime not in GEMINI_AUDIO:
            data, mime = to_mp3(data, mime)
        if kind == "photo" and not mime.startswith("image/"):
            mime = {".png": "image/png", ".webp": "image/webp", ".heic": "image/heic"}.get(ext.lower(), "image/jpeg")
        return jsonify(bot.handle(phone, kind, text or None, data, mime, f"/uploads/{name}"))
    if not text:
        return jsonify({"error": "empty"}), 400
    return jsonify(bot.handle(phone, "text", text))


@app.post("/api/inbox")
def inbox():
    """Replay a messages input file (JSON list of {from, text}) as a stream."""
    f = request.files.get("file")
    items = json.loads(f.read().decode("utf-8")) if f else (request.json or [])
    out = []
    for m in items:
        out.append({"from": m.get("from") or m.get("phone"), "text": m.get("text"),
                    **bot.handle(m.get("from") or m.get("phone"), "text", m.get("text"))})
    return jsonify(out)


@app.get("/uploads/<path:name>")
def uploads(name):
    return send_file(os.path.join(UPLOADS, os.path.basename(name)))


@app.get("/api/chat/<path:phone>")
def chat(phone):
    phone = loader.norm_phone(phone)
    return J(db.q("SELECT * FROM messages WHERE phone=%s ORDER BY id", (phone,)))


@app.get("/api/practice")
def practice():
    path = os.path.join(BASE, "data", "practice_messages.json")
    return jsonify(json.load(open(path, encoding="utf-8")) if os.path.exists(path) else [])


@app.get("/api/customers")
def customers():
    return J(db.q("SELECT * FROM customers ORDER BY is_new, name NULLS LAST"))


# ---------------------------------------------------------------- owner dashboard
@app.get("/api/board")
def board():
    orders = db.q("""SELECT o.*, c.name AS customer,
                     (SELECT status FROM deliveries d WHERE d.order_id=o.id ORDER BY d.id DESC LIMIT 1) AS wa_status
                     FROM orders o LEFT JOIN customers c ON c.phone=o.phone
                     WHERE o.history=false AND o.status<>'cancelled' ORDER BY o.updated_at DESC""")
    prods = E.products()
    sold = E.sold_today()
    last = {r["sku"]: {"delta": float(r["delta"]), "reason": r["reason"], "order_id": r["order_id"]}
            for r in db.q("SELECT DISTINCT ON (sku) sku, delta, reason, order_id FROM stock_moves ORDER BY sku, id DESC")}
    for p in prods:
        p["last_move"] = last.get(p["sku"])
        p["alert"] = E.low_stock(p)
        p["sold_today"] = sold.get(p["sku"], 0.0)
        p["days_left"] = round(p["stock"] / p["sold_today"], 1) if p["sold_today"] > 0 else None
    today = db.one("""SELECT COUNT(DISTINCT order_id) AS orders, COALESCE(SUM(amount),0) AS sales,
                      COALESCE(SUM(amount) FILTER (WHERE payment='credit'),0) AS credit,
                      COALESCE(SUM(amount) FILTER (WHERE payment='cash'),0) AS cash
                      FROM ledger WHERE day=CURRENT_DATE AND kind IN ('sale','adjustment')""")
    items = db.q("""SELECT l->>'name' AS name, SUM((l->>'amount')::numeric) AS amount
                    FROM orders o, jsonb_array_elements(o.lines) l
                    WHERE o.history=false AND o.status IN ('new','packed','delivered') AND o.created_at::date=CURRENT_DATE
                    AND COALESCE((l->>'removed')::boolean,false)=false GROUP BY 1 ORDER BY 2 DESC""")
    decisions = db.q("SELECT d.*, c.name AS customer FROM decisions d LEFT JOIN customers c ON c.phone=d.phone "
                     "WHERE d.status='open' ORDER BY d.id DESC")
    tok = db.one("SELECT COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout FROM traces "
                 "WHERE created_at::date=CURRENT_DATE")
    return J({"orders": orders, "products": prods, "summary": {**today, "items": items, **tok},
              "decisions": decisions})


@app.get("/api/orders/<int:oid>")
def order(oid):
    o = db.one("SELECT * FROM orders WHERE id=%s", (oid,))
    if not o:
        return jsonify({"error": "not found"}), 404
    vers = db.q("SELECT * FROM order_versions WHERE order_id=%s ORDER BY version", (oid,))
    for v in vers:
        v["verify_url"] = verify.url_for(oid, v["version"])
    dels = db.q("SELECT * FROM deliveries WHERE order_id=%s ORDER BY id DESC", (oid,))
    return J({"order": o, "versions": vers, "whatsapp": bot.whatsapp_text(oid) if o["version"] else None,
              "deliveries": dels})


@app.post("/api/orders/<int:oid>/send-receipt")
def resend_receipt(oid):
    return jsonify(whatsapp.send_receipt(oid, (request.get_json(silent=True) or {}).get("lang")))


@app.get("/verify/<token>")
def verify_page(token):
    """Opened by scanning the QR code on an invoice."""
    v = verify.resolve(token)
    return render_template("verify.html", v=v), (200 if v["valid"] else 404)


@app.get("/api/verify/<token>")
def verify_api(token):
    v = verify.resolve(token, count_scan=False)
    return jsonify(v), (200 if v["valid"] else 404)


@app.get("/api/whatsapp/check")
def wa_check():
    """Live 'is this a WhatsApp account?' check for the number box (cached per number)."""
    return jsonify(whatsapp.lookup(request.args.get("phone", ""), request.args.get("cached") == "1"))


@app.post("/api/whatsapp/mode")
def wa_mode():
    """Tests switch real sending off/on: {"dry_run": true|false}."""
    whatsapp.FORCE_DRY["on"] = bool((request.get_json(silent=True) or {}).get("dry_run"))
    return jsonify(whatsapp.state())


@app.get("/api/whatsapp/status")
def wa_status():
    return jsonify(whatsapp.state())


@app.post("/api/orders/<int:oid>/status")
def order_status(oid):
    st = request.json.get("status")
    flow = {"new": "packed", "packed": "delivered"}
    o = db.one("SELECT status FROM orders WHERE id=%s", (oid,))
    if not o or flow.get(o["status"]) != st:
        return jsonify({"ok": False, "error": f"cannot move {o and o['status']} -> {st}"}), 400
    db.run("UPDATE orders SET status=%s, updated_at=now() WHERE id=%s", (st, oid))
    return jsonify({"ok": True})


@app.post("/api/orders/<int:oid>/correct")
def order_correct(oid):
    b = request.json
    return jsonify(bot.owner_correct_line(oid, b["line_id"], b["sku"]))


@app.post("/api/decisions/<int:did>")
def decide(did):
    b = request.json
    return J(bot.owner_resolve(did, b.get("action", "approve"), b.get("note")))


def _num_arg(v, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if x < 0:
        raise ValueError(f"{name} can't be negative")
    return x


UNITS = ("kg", "pack", "dozen", "piece")


@app.post("/api/products")
def product_add():
    """Owner adds a new item to the catalog. Everything validated in code; the bot can sell it immediately."""
    import re as _re
    b = request.get_json(silent=True) or {}
    errs = {}
    name = " ".join(str(b.get("name") or "").split())
    if not 2 <= len(name) <= 80:
        errs["name"] = "Enter a name (2–80 characters)"
    sku = _re.sub(r"[^A-Z0-9]+", "-", str(b.get("sku") or "").upper()).strip("-")
    if not sku:
        base = _re.sub(r"[^A-Z0-9]+", "", name.upper())[:4] or "ITEM"
        n = 1
        while db.one("SELECT 1 AS x FROM products WHERE sku=%s", (f"{base}-{n:02d}",)):
            n += 1
        sku = f"{base}-{n:02d}"
    elif not _re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,19}", sku):
        errs["sku"] = "SKU: 2–20 letters, digits or dashes"
    elif db.one("SELECT 1 AS x FROM products WHERE sku=%s", (sku,)):
        errs["sku"] = f"{sku} already exists"
    if name and db.one("SELECT 1 AS x FROM products WHERE lower(name)=lower(%s)", (name,)):
        errs["name"] = "An item with this name already exists"
    unit = str(b.get("unit") or "").lower()
    if unit not in UNITS:
        errs["unit"] = "Choose a unit: " + ", ".join(UNITS)
    aliases = sorted({a.strip().lower() for a in _re.split(r"[,;/]", str(b.get("aliases") or "")) if a.strip()})
    if any(len(a) > 30 for a in aliases):
        errs["aliases"] = "Each alias must be 30 characters or less"

    def num(key, label, required=False, positive=False):
        v = b.get(key)
        if v in (None, ""):
            if required:
                errs[key] = f"Enter {label}"
            return None
        try:
            x = float(v)
        except (TypeError, ValueError):
            errs[key] = f"{label.capitalize()} must be a number"
            return None
        if x < 0 or (positive and x == 0) or x > 10_000_000:
            errs[key] = f"{label.capitalize()} must be {'more than' if positive else 'at least'} 0"
            return None
        return x

    price = num("price", "a price", required=True, positive=True)
    stock = num("stock", "opening stock", required=True)
    reorder = num("reorder", "reorder level")
    full = num("full", "full level")
    bulk_min = num("bulk_min", "bulk quantity", positive=True)
    bulk_price = num("bulk_price", "bulk price", positive=True)
    piece_price = num("piece_price", "per-piece price", positive=True)
    if (bulk_min is None) != (bulk_price is None) and "bulk_min" not in errs and "bulk_price" not in errs:
        errs["bulk_price"] = "Give both bulk quantity and bulk price, or neither"
    if bulk_price is not None and price is not None and bulk_price >= price:
        errs["bulk_price"] = "Bulk price must be lower than the normal price"
    if piece_price is not None and unit != "dozen":
        errs["piece_price"] = "Per-piece price only applies to items sold by the dozen"
    if full is not None and stock is not None and full < stock:
        full = stock
    if errs:
        return jsonify({"ok": False, "errors": errs}), 400
    rule = f"{bulk_min:g}+ {unit}: Rs {bulk_price:g}/{unit}" if bulk_min else (f"None (Rs {piece_price:g}/egg)" if piece_price else "None")
    with db.conn() as c:
        c.execute("""INSERT INTO products (sku,name,aliases,unit,price,bulk_rule,bulk_min,bulk_price,piece_price,stock,
                                           full_level,reorder_level,updated_at)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())""",
                  (sku, name, aliases or [name.lower().split()[0]], unit, price, rule, bulk_min, bulk_price, piece_price,
                   stock, full or stock, reorder))
        if stock:
            c.execute("INSERT INTO stock_moves (sku, delta, reason) VALUES (%s,%s,'new item added')", (sku, stock))
    return jsonify({"ok": True, "sku": sku})


@app.delete("/api/products/<sku>")
def product_remove(sku):
    """Remove an item added by mistake. Blocked once it appears in any order (keeps invoices and reports correct)."""
    used = db.one("""SELECT o.id FROM orders o, jsonb_array_elements(o.lines) l
                     WHERE l->>'sku'=%s LIMIT 1""", (sku,))
    if used:
        return jsonify({"ok": False, "error": f"{sku} is in order #{used['id']}, so it can't be removed. Set its stock to 0 instead."}), 409
    with db.conn() as c:
        r = c.execute("DELETE FROM products WHERE sku=%s RETURNING sku", (sku,)).fetchone()
        if not r:
            return jsonify({"ok": False, "error": "Unknown SKU"}), 404
        c.execute("DELETE FROM daily_prices WHERE sku=%s", (sku,))
        c.execute("INSERT INTO stock_moves (sku, delta, reason) VALUES (%s, 0, 'item removed')", (sku,))
    return jsonify({"ok": True})


@app.post("/api/stock/<sku>/restock")
def stock_restock(sku):
    """Add delivered quantity (instead of overwriting). Raises the 'full' level if the shelf now holds more."""
    try:
        qty = _num_arg((request.get_json(silent=True) or {}).get("qty"), "Quantity")
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    if qty <= 0:
        return jsonify({"ok": False, "error": "Quantity must be more than 0"}), 400
    with db.conn() as c:
        r = c.execute("""UPDATE products SET stock=stock+%s, full_level=GREATEST(COALESCE(full_level,0), stock+%s), updated_at=now()
                         WHERE sku=%s RETURNING stock""", (qty, qty, sku)).fetchone()
        if not r:
            return jsonify({"ok": False, "error": "Unknown SKU"}), 404
        c.execute("INSERT INTO stock_moves (sku, delta, reason) VALUES (%s,%s,'restock')", (sku, qty))
    return jsonify({"ok": True, "stock": float(r["stock"])})


@app.get("/api/stock/<sku>/history")
def stock_history(sku):
    return J(db.q("SELECT * FROM stock_moves WHERE sku=%s ORDER BY id DESC LIMIT 40", (sku,)))


@app.post("/api/stock/<sku>")
def stock_update(sku):
    b = request.get_json(silent=True) or {}
    try:
        for k, label in (("stock", "Stock"), ("price", "Price"), ("reorder", "Reorder level")):
            if b.get(k) is not None:
                b[k] = _num_arg(b[k], label)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    with db.conn() as c:
        if b.get("reorder") is not None:
            c.execute("UPDATE products SET reorder_level=%s WHERE sku=%s", (b["reorder"], sku))
        if b.get("stock") is not None:
            cur = c.execute("SELECT stock FROM products WHERE sku=%s", (sku,)).fetchone()
            c.execute("""UPDATE products SET stock=%s, full_level=GREATEST(COALESCE(full_level,0), %s), updated_at=now()
                         WHERE sku=%s""", (b["stock"], b["stock"], sku))
            c.execute("INSERT INTO stock_moves (sku, delta, reason) VALUES (%s,%s,'owner stock update')",
                      (sku, float(b["stock"]) - float(cur["stock"])))
        if b.get("price") is not None:
            c.execute("""INSERT INTO daily_prices (sku, day, price) VALUES (%s, CURRENT_DATE, %s)
                         ON CONFLICT (sku, day) DO UPDATE SET price=EXCLUDED.price""", (sku, b["price"]))
    return jsonify({"ok": True})


@app.get("/api/traces")
def traces():
    phone = request.args.get("phone")
    if phone:
        return J(db.q("SELECT * FROM traces WHERE phone=%s ORDER BY id DESC LIMIT 300", (loader.norm_phone(phone),)))
    return J(db.q("SELECT * FROM traces ORDER BY id DESC LIMIT 300"))


@app.post("/api/admin/load")
def admin_load():
    """Load new catalog/stock/customers/daily prices supplied at judging (input files)."""
    fs = request.files
    if not fs:
        return jsonify(loader.load_default_files())
    out = {}
    if "catalog" in fs and "customers" in fs:
        out = loader.reset_and_load(fs["catalog"].read().decode("utf-8-sig"), fs["customers"].read().decode("utf-8-sig"),
                                    fs["prices"].read().decode("utf-8-sig") if "prices" in fs else None)
    else:
        if "catalog" in fs:
            out["catalog"] = loader.load_catalog(fs["catalog"].read().decode("utf-8-sig"))
        if "customers" in fs:
            out["customers"] = loader.load_customers(fs["customers"].read().decode("utf-8-sig"))
        if "prices" in fs:
            out["daily_prices"] = loader.load_daily_prices(fs["prices"].read().decode("utf-8-sig"))
    return jsonify(out)


# ---------------------------------------------------------------- outputs
@app.get("/invoice/<int:oid>.pdf")
def invoice_pdf(oid):
    lang = request.args.get("lang", "en")
    v = request.args.get("v", type=int)
    o = db.one("SELECT version FROM orders WHERE id=%s", (oid,))
    if not o or not o["version"]:
        return jsonify({"error": "invoice is available after the order is confirmed"}), 404
    pdf = invoice.build(oid, lang, v)
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f"{'attachment' if request.args.get('dl') else 'inline'}; filename=invoice_{oid}_v{v or 'latest'}_{lang}.pdf"})


def csv_response(rows, header, name):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={name}"})


@app.get("/report/stock-sales.pdf")
def report_pdf():
    """Current stock + the day's sales with customers, items, quantity and price."""
    day = request.args.get("day") or str(date.today())
    pdf = report.build(day)
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f"{'attachment' if request.args.get('dl') else 'inline'}; filename=stock_sales_report_{day}.pdf"})


@app.get("/export/stock.csv")
def export_stock():
    rows = [[p["sku"], p["name"], E.fmt_qty(p["stock"]), p["unit"], p["today_price"], p["bulk_rule"] or "",
             E.low_stock(p) or "ok"] for p in E.products()]
    return csv_response(rows, ["SKU", "Item Name", "Stock", "Unit", "Price Today (Rs)", "Bulk Rule", "Alert"],
                        f"stock_{date.today()}.csv")


@app.get("/export/ledger.csv")
def export_ledger():
    day = request.args.get("day") or str(date.today())
    rows = db.q("""SELECT l.created_at, l.order_id, l.phone, c.name, l.kind, l.payment, l.amount, l.balance_after, l.note
                   FROM ledger l LEFT JOIN customers c ON c.phone=l.phone WHERE l.day=%s ORDER BY l.id""", (day,))
    data = [[str(r["created_at"])[:19], r["order_id"], r["phone"], r["name"] or "", r["kind"], r["payment"],
             float(r["amount"]), "" if r["balance_after"] is None else float(r["balance_after"]), r["note"]] for r in rows]
    sales = sum(d[6] for d in data)
    credit = sum(d[6] for d in data if d[5] == "credit")
    data += [[], ["TOTAL SALES", "", "", "", "", "", sales], ["ON CREDIT", "", "", "", "", "", credit],
             ["CASH", "", "", "", "", "", sales - credit], [], ["CUSTOMER", "PHONE", "CREDIT LIMIT", "BALANCE"]]
    for cu in db.q("SELECT * FROM customers ORDER BY name NULLS LAST"):
        data.append([cu["name"] or "(new)", cu["phone"], float(cu["credit_limit"]), float(cu["balance"])])
    return csv_response(data, ["Time", "Order", "Phone", "Customer", "Type", "Payment", "Amount (Rs)",
                               "Credit Balance After", "Note"], f"sales_credit_ledger_{day}.csv")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False, threaded=True)
