"""PDF report: current stock + the day's sales (every order with customer, items, quantity and price),
plus totals by customer and by item. All numbers come from the database (code, not the LLM)."""
import os
from datetime import date, datetime

from fpdf import FPDF

from . import db, engine as E
from .rules import BASE

FONTS = os.path.join(BASE, "static", "fonts")
SHOP = os.environ.get("SHOP_NAME", "Kiryana & Wholesale Store")
BLUE, INK, MUTED = (11, 61, 145), (25, 28, 38), (110, 116, 130)
ST_COL = {"OK": (29, 158, 117), "Low": (183, 121, 31), "Out": (196, 60, 60)}


def rs(x):
    x = float(x or 0)
    return f"Rs {int(round(x)):,}" if abs(x - round(x)) < 0.005 else f"Rs {x:,.2f}"


def q(x):
    x = float(x or 0)
    return str(int(x)) if x == int(x) else f"{x:g}"


class Report(FPDF):
    def __init__(self, day):
        super().__init__(format="A4")
        self.day = day
        self.add_font("dv", "", os.path.join(FONTS, "DejaVuSans.ttf"))
        self.add_font("dv", "B", os.path.join(FONTS, "DejaVuSans-Bold.ttf"))
        self.set_auto_page_break(True, 16)
        self.alias_nb_pages()

    def footer(self):
        self.set_y(-11)
        self.set_font("dv", "", 7)
        self.set_text_color(*MUTED)
        self.cell(0, 5, f"{SHOP} · stock & sales report {self.day} · page {self.page_no()}/{{nb}}", align="C")

    def section(self, title, sub=""):
        if self.get_y() > 232:
            self.add_page()
        self.ln(4)
        self.set_font("dv", "B", 12)
        self.set_text_color(*BLUE)
        self.cell(0, 7, title, new_x="LMARGIN", new_y="NEXT")
        if sub:
            self.set_font("dv", "", 8)
            self.set_text_color(*MUTED)
            self.cell(0, 4.5, sub, new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(*INK)
        self.ln(1)

    def table(self, cols, rows, widths, aligns=None, bold_last=False, colors=None):
        aligns = aligns or ["L"] * len(cols)
        self.set_font("dv", "B", 8)
        self.set_fill_color(232, 238, 249)
        for c, w, a in zip(cols, widths, aligns):
            self.cell(w, 7, c, border=1, fill=True, align=a if a != "L" else "L")
        self.ln()
        self.set_font("dv", "", 8)
        for i, r in enumerate(rows):
            if self.get_y() > 272:
                self.add_page()
            last = bold_last and i == len(rows) - 1
            self.set_font("dv", "B" if last else "", 8)
            self.set_fill_color(*((246, 247, 251) if i % 2 else (255, 255, 255)))
            for j, (v, w, a) in enumerate(zip(r, widths, aligns)):
                col = colors(i, j) if colors else None
                if col:
                    self.set_text_color(*col)
                self.cell(w, 6.2, str(v), border=1, fill=True, align=a)
                self.set_text_color(*INK)
            self.ln()


def build(day=None):
    day = day or date.today().isoformat()
    prods = E.products()
    sold = E.sold_today() if day == date.today().isoformat() else {}
    orders = db.q("""SELECT o.*, c.name AS customer, c.balance FROM orders o LEFT JOIN customers c ON c.phone=o.phone
                     WHERE o.history=false AND o.version>0 AND o.created_at::date=%s ORDER BY o.id""", (day,))
    live = [o for o in orders if o["status"] != "cancelled"]
    cancelled = [o for o in orders if o["status"] == "cancelled"]
    led = db.one("""SELECT COALESCE(SUM(amount),0) AS sales,
                    COALESCE(SUM(amount) FILTER (WHERE payment='credit'),0) AS credit,
                    COALESCE(SUM(amount) FILTER (WHERE payment<>'credit'),0) AS cash
                    FROM ledger WHERE day=%s AND kind IN ('sale','adjustment','cancel')""", (day,))
    stock_value = sum(p["stock"] * p["today_price"] for p in prods)
    low = [p for p in prods if E.low_stock(p) == "low"]
    out = [p for p in prods if E.low_stock(p) == "out"]

    pdf = Report(day)
    pdf.add_page()
    # header band
    pdf.set_fill_color(*BLUE)
    pdf.rect(0, 0, 210, 30, "F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("dv", "B", 17)
    pdf.set_xy(12, 7)
    pdf.cell(0, 9, "Stock & Sales Report")
    pdf.set_font("dv", "", 9)
    pdf.set_xy(12, 17)
    pdf.cell(0, 6, f"{SHOP}   ·   Sales day {day}   ·   Generated {datetime.now():%Y-%m-%d %H:%M}")
    pdf.set_text_color(*INK)

    # KPI tiles
    kpis = [("Orders", str(len(live))), ("Sales", rs(led["sales"])), ("Cash", rs(led["cash"])),
            ("On credit", rs(led["credit"])), ("Stock value", rs(stock_value)), ("Low / out", f"{len(low)} / {len(out)}")]
    x0, y0, w = 12, 36, 30.6
    for i, (label, val) in enumerate(kpis):
        x = x0 + i * (w + 1.6)
        pdf.set_fill_color(244, 246, 252)
        pdf.rect(x, y0, w, 17, "F")
        pdf.set_xy(x + 2, y0 + 2)
        pdf.set_font("dv", "", 7)
        pdf.set_text_color(*MUTED)
        pdf.cell(w - 4, 4, label)
        pdf.set_xy(x + 2, y0 + 7.5)
        pdf.set_font("dv", "B", 10.5 if len(val) < 12 else 8.5)
        pdf.set_text_color(*INK)
        pdf.cell(w - 4, 6, val)
    pdf.set_y(y0 + 20)

    # 1. current stock
    pdf.section("1. Current stock", "Full = stock when loaded/restocked. Status: Low at or below the reorder level.")
    rows = []
    for p in prods:
        st = E.low_stock(p)
        rows.append([p["sku"], p["name"], f"{q(p['stock'])} {p['unit']}", f"{q(p['full'])}", f"{q(p['reorder'])}",
                     f"{round(p['stock'] / (p['full'] or 1) * 100)}%", "Out" if st == "out" else "Low" if st == "low" else "OK",
                     f"{q(sold.get(p['sku'], 0))}" if sold else "-", rs(p["today_price"]), rs(p["stock"] * p["today_price"])])
    rows.append(["", "Total stock value", "", "", "", "", "", "", "", rs(stock_value)])
    pdf.table(["SKU", "Item", "Stock", "Full", "Reorder", "Left", "Status", "Sold", "Price", "Value"], rows,
              [17, 46, 19, 12, 15, 11, 13, 11, 20, 22], ["L", "L", "R", "R", "R", "R", "C", "R", "R", "R"], bold_last=True,
              colors=lambda i, j: ST_COL.get(rows[i][6]) if j == 6 else None)

    # 2. sales records per order
    pdf.section(f"2. Sales records — {day}", f"{len(live)} order(s); each with customer, items, quantity and price."
                + (f" {len(cancelled)} cancelled order(s) listed at the end." if cancelled else ""))
    if not live:
        pdf.set_font("dv", "", 9)
        pdf.cell(0, 7, "No confirmed orders on this day.", new_x="LMARGIN", new_y="NEXT")
    for o in live:
        if pdf.get_y() > 245:
            pdf.add_page()
        pdf.set_font("dv", "B", 9)
        pdf.set_fill_color(225, 232, 248)
        head = (f"Order #{o['id']}  ·  {o['created_at']:%H:%M}  ·  {o['customer'] or 'New customer'} ({o['phone']})  ·  "
                f"{o['payment']}  ·  {o['status'].replace('_', ' ')}" + (f"  ·  v{o['version']}" if o["version"] > 1 else ""))
        pdf.cell(186, 7, head, border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
        items = [l for l in o["lines"] if not l.get("removed")]
        rows = [[l["name"], l.get("display") or f"{q(l['qty'])} {l['unit']}", rs(l["unit_price"]), rs(l["amount"])] for l in items]
        rows.append(["Order total", "", "", rs(o["total"])])
        pdf.table(["Item", "Quantity", "Unit price", "Amount"], rows, [96, 30, 30, 30], ["L", "R", "R", "R"], bold_last=True)
        pdf.ln(2.5)

    # 3. by customer
    pdf.section("3. Sales by customer")
    agg = {}
    for o in live:
        a = agg.setdefault(o["phone"], {"name": o["customer"] or "New customer", "orders": 0, "items": 0, "total": 0.0,
                                       "credit": 0.0, "balance": o["balance"]})
        a["orders"] += 1
        a["items"] += sum(1 for l in o["lines"] if not l.get("removed"))
        a["total"] += float(o["total"])
        if o["payment"] == "credit":
            a["credit"] += float(o["total"])
    rows = [[a["name"], ph, a["orders"], a["items"], rs(a["total"]), rs(a["credit"]), rs(a["balance"])]
            for ph, a in sorted(agg.items(), key=lambda kv: -kv[1]["total"])]
    rows.append(["All customers", "", sum(a["orders"] for a in agg.values()), sum(a["items"] for a in agg.values()),
                 rs(sum(a["total"] for a in agg.values())), rs(sum(a["credit"] for a in agg.values())), ""])
    pdf.table(["Customer", "Phone", "Orders", "Items", "Total", "On credit", "Khata balance"], rows,
              [42, 34, 15, 14, 27, 27, 27], ["L", "L", "R", "R", "R", "R", "R"], bold_last=True)

    # 4. by item
    pdf.section("4. Sales by item")
    items = {}
    for o in live:
        for l in o["lines"]:
            if l.get("removed"):
                continue
            it = items.setdefault(l["sku"], {"name": l["name"], "unit": l["unit"], "qty": 0.0, "amount": 0.0, "orders": 0})
            it["qty"] += float(l["qty"])
            it["amount"] += float(l["amount"])
            it["orders"] += 1
    rows = [[it["name"], f"{q(round(it['qty'], 3))} {it['unit']}", it["orders"], rs(it["amount"] / it["qty"] if it["qty"] else 0),
             rs(it["amount"])] for it in sorted(items.values(), key=lambda x: -x["amount"])]
    rows.append(["All items", "", "", "", rs(sum(it["amount"] for it in items.values()))])
    pdf.table(["Item", "Quantity sold", "Orders", "Avg price", "Revenue"], rows, [80, 32, 18, 28, 28],
              ["L", "R", "R", "R", "R"], bold_last=True)

    if cancelled:
        pdf.section("Cancelled orders")
        pdf.table(["Order", "Customer", "Phone", "Was total"],
                  [[f"#{o['id']}", o["customer"] or "New customer", o["phone"], rs(o["total"])] for o in cancelled],
                  [20, 70, 50, 46], ["L", "L", "L", "R"])
    return bytes(pdf.output())
