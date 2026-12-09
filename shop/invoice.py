"""PDF invoice (English / Urdu) with highlighted changes for edited versions."""
import os
import re
from datetime import datetime

import qrcode
from fpdf import FPDF

from . import db, engine as E, verify
from .rules import BASE

FONTS = os.path.join(BASE, "static", "fonts")
SHOP = os.environ.get("SHOP_NAME", "Kiryana & Wholesale Store")

UR = {"invoice": "رسید", "order": "آرڈر نمبر", "version": "ورژن", "customer": "گاہک", "phone": "فون",
      "date": "تاریخ", "delivery": "ڈیلیوری", "item": "آئٹم", "qty": "مقدار", "rate": "ریٹ", "amount": "رقم",
      "total": "کل رقم", "payment": "ادائیگی", "credit": "ادھار (کھاتہ)", "cash": "نقد", "balance": "کھاتہ بیلنس",
      "removed": "ہٹا دیا گیا", "changed": "تبدیل شدہ", "was": "پہلے", "thanks": "شکریہ! دوبارہ تشریف لائیں",
      "status": "اسٹیٹس", "changes": "تبدیلیاں", "scan": "تصدیق کے لیے اسکین کریں"}
EN = {k: k.capitalize() for k in UR}
EN.update(scan="Scan to verify", order="Order #", credit="Credit (khata)", cash="Cash", balance="Khata balance", was="was",
          thanks="Thank you for shopping with us!", removed="removed", changed="changed")


def rs(x):
    x = float(x)
    return f"Rs {int(x):,}" if x == int(x) else f"Rs {x:,.2f}"


def build(order_id, lang="en", version=None):
    o = db.one("SELECT * FROM orders WHERE id=%s", (order_id,))
    if not o:
        raise KeyError(order_id)
    lines, total, delivery, changes = o["lines"], o["total"], o["delivery"], []
    ver = version or o["version"]
    v = db.one("SELECT * FROM order_versions WHERE order_id=%s AND version=%s", (order_id, ver))
    if v:
        lines, total, delivery, changes = v["lines"], v["total"], v["delivery"], v["changes"] or []
    cust = db.one("SELECT * FROM customers WHERE phone=%s", (o["phone"],)) or {}
    T = UR if lang == "ur" else EN
    rtl = lang == "ur"

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, 15)
    pdf.add_font("dv", "", os.path.join(FONTS, "DejaVuSans.ttf"))
    pdf.add_font("dv", "B", os.path.join(FONTS, "DejaVuSans-Bold.ttf"))
    pdf.add_font("ur", "", os.path.join(FONTS, "NotoNaskhArabic-Regular.ttf"))
    pdf.add_font("ur", "B", os.path.join(FONTS, "NotoNaskhArabic-Bold.ttf"))
    pdf.set_fallback_fonts(["dv"])
    if rtl:
        pdf.set_text_shaping(use_shaping_engine=True, direction="rtl", script="arab", language="urd")
    F = "ur" if rtl else "dv"
    A = "R" if rtl else "L"
    pdf.add_page()

    # header band
    pdf.set_fill_color(11, 61, 145)
    pdf.rect(0, 0, 210, 34, "F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_font(F, "B", 18)
    pdf.set_xy(10, 7)
    pdf.cell(190, 10, f"{SHOP} — {T['invoice']}", align=A)
    pdf.set_font(F, "", 10)
    pdf.set_xy(10, 19)
    pdf.cell(190, 8, f"{T['order']} {order_id}   ·   {T['version']} v{ver}   ·   {T['status']}: {o['status']}", align=A)
    pdf.set_text_color(20, 20, 20)

    def shaping(on):
        if rtl:
            pdf.set_text_shaping(use_shaping_engine=on, direction="rtl" if on else "ltr", script="arab" if on else None,
                                 language="urd" if on else None)

    # unique QR for this invoice version -> /verify/<token>
    vurl = verify.url_for(order_id, ver)
    qr = qrcode.QRCode(border=1, box_size=8, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(vurl)
    qx = 10 if rtl else 166
    pdf.image(qr.make_image(fill_color="black", back_color="white").get_image(), x=qx, y=38, w=34, h=34)
    shaping(rtl)
    pdf.set_font(F, "B", 7)
    pdf.set_xy(qx - 3, 72.5)
    pdf.cell(40, 4, f"{T['scan']} · v{ver}", align="C")
    shaping(False)
    pdf.set_font("dv", "", 4.5)
    pdf.set_text_color(110, 110, 110)
    pdf.set_xy(qx - 6, 76.5)
    pdf.cell(46, 3, vurl, align="C")
    pdf.set_text_color(20, 20, 20)
    shaping(True)
    pdf.set_y(40)

    def kv(k, val):
        if not rtl:
            pdf.set_font(F, "B", 10)
            pdf.cell(0, 6, f"{T[k]}: {val}", align=A, new_x="LMARGIN", new_y="NEXT")
            return
        y = pdf.get_y()
        ur_val = bool(re.search(r"[\u0600-\u06FF]", str(val)))
        shaping(ur_val)
        pdf.set_font(F if ur_val else "dv", "", 10)
        pdf.set_xy(10, y)
        pdf.cell(150, 6, str(val), align="R")
        shaping(True)
        pdf.set_font(F, "B", 10)
        pdf.set_xy(160, y)
        pdf.cell(40, 6, f"{T[k]}:", align="R", new_x="LMARGIN", new_y="NEXT")

    kv("customer", cust.get("name") or "-")
    kv("phone", o["phone"])
    kv("date", datetime.now().strftime("%Y-%m-%d %H:%M"))
    kv("delivery", E.delivery_label(delivery))
    pay = T["credit"] if o["payment"] == "credit" else T["cash"]
    kv("payment", pay)
    pdf.ln(3)
    pdf.set_y(max(pdf.get_y(), 83))  # keep the table below the QR code and its caption

    cols = [("item", 82), ("qty", 30), ("rate", 34), ("amount", 34)]
    if rtl:
        cols = cols[::-1]
    pdf.set_fill_color(232, 238, 249)
    pdf.set_font(F, "B", 10)
    for k, w in cols:
        pdf.cell(w, 9, T[k], border=1, fill=True, align="C")
    pdf.ln()
    for l in lines:
        removed, changed = l.get("removed"), l.get("changed")
        if removed:
            pdf.set_fill_color(253, 226, 226)
        elif changed:
            pdf.set_fill_color(255, 243, 176)
        else:
            pdf.set_fill_color(255, 255, 255)
        name = l["name"]
        if removed:
            name += f"  [{T['removed']}]"
        elif changed:
            prev = l.get("prev")
            name += f"  [{T['changed']}" + (f", {T['was']} {prev['display']}]" if prev else "]")
        vals = {"item": name, "qty": l["display"], "rate": rs(l["unit_price"]),
                "amount": rs(0 if removed else l["amount"])}
        h = 8
        for k, w in cols:
            urdu_cell = rtl and k == "item" and (removed or changed)
            shaping(urdu_cell)
            size = 9 if not urdu_cell else 8
            pdf.set_font(F if urdu_cell else "dv", "B" if (changed or removed) else "", size)
            while size > 5 and pdf.get_string_width(vals[k]) > w - 2:
                size -= 0.5
                pdf.set_font_size(size)
            pdf.cell(w, h, vals[k], border=1, fill=True, align=("R" if rtl else "L") if k == "item" else "C")
        shaping(True)
        pdf.ln()
    pdf.set_font(F, "B", 12)
    pdf.set_fill_color(11, 61, 145)
    pdf.set_text_color(255, 255, 255)
    if rtl:
        y = pdf.get_y()
        shaping(False); pdf.set_font("dv", "B", 12)
        pdf.cell(130, 10, rs(total), border="LTB", fill=True, align="L")
        shaping(True); pdf.set_font(F, "B", 12)
        pdf.cell(50, 10, T["total"], border="RTB", fill=True, align="R", new_x="LMARGIN", new_y="NEXT")
    else:
        pdf.cell(180, 10, f"{T['total']}: {rs(total)}", border=1, fill=True, align="R",
                 new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(20, 20, 20)
    if o["payment"] == "credit" and cust:
        pdf.set_font(F, "", 10)
        kv("balance", rs(cust["balance"]))
    if changes:
        pdf.ln(2)
        pdf.set_font(F, "B", 10)
        pdf.cell(0, 7, f"{T['changes']} (v{ver}):", align=A, new_x="LMARGIN", new_y="NEXT")
        shaping(False)
        pdf.set_font("dv", "", 9)
        for c in changes:
            pdf.cell(0, 6, f"• {c}", align=A, new_x="LMARGIN", new_y="NEXT")
        shaping(True)
    pdf.ln(6)
    pdf.set_font(F, "", 10)
    pdf.cell(0, 8, T["thanks"], align="C")
    return bytes(pdf.output())
