"""End-to-end Selenium test of the HackShpere Round 2 judging sequence.

Drives the real UI (customer chat + owner dashboard + trace + receipt preview) in Chrome and
checks every reply. The app must be running first:

    .venv/bin/python app.py
    .venv/bin/python tests/e2e_selenium.py                 # headless
    .venv/bin/python tests/e2e_selenium.py --headed        # watch it run
    .venv/bin/python tests/e2e_selenium.py --voice my_note.ogg   # also send a real voice note

Writes tests/output/report.html with pass/fail per check and screenshots.
WARNING: resets the app data to the sample input files before starting.
"""
import argparse
import html
import os
import re
import sys
import time
from datetime import datetime

import requests
from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
FIX = os.path.join(HERE, "fixtures")
SAMPLE_CUSTOMER = "+92-300-0000001"

results = []  # (section, name, ok, detail, screenshot)
section = "setup"


def check(name, ok, detail="", shot=None):
    results.append((section, name, bool(ok), str(detail)[:600], shot))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        -> {str(detail)[:300]}"))
    return ok


def has(text, *words):
    t = (text or "").lower()
    return all(w.lower() in t for w in words)


class App:
    def __init__(self, url, headed):
        self.url = url.rstrip("/")
        o = webdriver.ChromeOptions()
        if not headed:
            o.add_argument("--headless=new")
        o.add_argument("--window-size=1440,900")
        o.add_argument("--use-fake-ui-for-media-stream")
        o.add_experimental_option("prefs", {"download.default_directory": os.path.join(OUT, "downloads")})
        self.d = webdriver.Chrome(options=o)
        self.d.get(self.url)
        self.wait(lambda d: d.find_elements(By.CSS_SELECTOR, "#custSel option"), 20)
        self.shots = 0

    # ---------------------------------------------------------------- helpers
    def wait(self, cond, t=30):
        return WebDriverWait(self.d, t, poll_frequency=0.25).until(cond)

    def js(self, code, *args):
        return self.d.execute_script(code, *args)

    def shot(self, name):
        self.shots += 1
        fn = f"{self.shots:02d}_{re.sub(r'[^a-z0-9]+', '_', name.lower())[:40]}.png"
        self.d.save_screenshot(os.path.join(OUT, fn))
        return fn

    def api(self, path):
        return requests.get(self.url + path, timeout=30).json()

    def tab(self, view):
        self.d.find_element(By.CSS_SELECTOR, f".tab[data-view={view}]").click()
        time.sleep(1.2)

    def customer(self, phone):
        self.tab("chat")
        opts = [o.get_attribute("value") for o in self.d.find_elements(By.CSS_SELECTOR, "#custSel option")]
        if phone in opts:
            Select(self.d.find_element(By.ID, "custSel")).select_by_value(phone)
        else:
            box = self.d.find_element(By.ID, "newPhone")
            box.clear(); box.send_keys(phone)
            self.d.find_element(By.ID, "useNum").click()
        self.wait(lambda d: self.js("return phone") == phone, 10)
        last, same = -1, 0
        while same < 3:  # wait until this customer's chat has finished loading
            n = len(self.outs())
            same = same + 1 if n == last else 0
            last = n
            time.sleep(0.4)

    def outs(self):
        return self.js("return [...document.querySelectorAll('#chatBody .msg.out')].filter(m=>m.id!=='typingBubble').map(m=>m.innerText)")

    def _await_reply(self, before, timeout):
        self.wait(lambda d: not d.find_elements(By.ID, "typingBubble") and len(self.outs()) > before, timeout)
        time.sleep(0.6)
        return self.outs()[before:]

    def send(self, text, timeout=90):
        before = len(self.outs())
        box = self.d.find_element(By.ID, "msgIn")
        box.clear(); box.send_keys(text)
        self.d.find_element(By.ID, "sendBtn").click()
        try:
            new = self._await_reply(before, timeout)
        except TimeoutException:
            new = []
        reply = "\n".join(new)
        print(f"    >> {text}\n    << {reply.replace(chr(10), ' | ')[:220]}")
        return reply

    def send_file(self, path, timeout=120):
        before = len(self.outs())
        self.d.find_element(By.ID, "fileIn").send_keys(os.path.abspath(path))
        try:
            new = self._await_reply(before, timeout)
        except TimeoutException:
            new = []
        reply = "\n".join(new)
        print(f"    >> [file] {os.path.basename(path)}\n    << {reply.replace(chr(10), ' | ')[:220]}")
        return reply

    def answer_until_confirmed(self, reply, max_steps=6):
        """Say 'haan' to each question (one at a time) until the order is confirmed."""
        for _ in range(max_steps):
            if has(reply, "confirmed") or has(reply, "approval"):
                return reply
            if "1)" in reply and "2)" in reply:
                reply = self.send("1")
            else:
                reply = self.send("haan")
        return reply

    def order_id(self, reply):
        m = re.search(r"Order #(\d+)", reply)
        return int(m.group(1)) if m else None

    def decisions(self):
        return self.api("/api/board")["decisions"]


def main():
    global section
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:5000")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--voice", help="optional real voice-note file (ogg/mp3/m4a/wav/webm) from Sample Customer")
    ap.add_argument("--wa-number", help="number for the live WhatsApp check (default 03000000000, cached after first check)")
    args = ap.parse_args()
    os.makedirs(os.path.join(OUT, "downloads"), exist_ok=True)

    try:
        requests.get(args.url, timeout=5)
    except requests.RequestException:
        sys.exit(f"App is not running at {args.url}. Start it with: .venv/bin/python app.py")
    print("Resetting data to sample input files…")
    requests.post(args.url + "/api/admin/load", timeout=60)
    # never send real WhatsApp messages to the made-up test numbers
    r = requests.post(args.url + "/api/whatsapp/mode", json={"dry_run": True}, timeout=10)
    if r.status_code != 200 or r.json().get("mode") != "dry_run":
        sys.exit("Could not switch WhatsApp to test mode - aborting so no real messages are sent.")
    print("WhatsApp sending disabled for the test run.")

    app = App(args.url, args.headed)
    t0 = time.time()
    try:
        # =========================================================== 1. multi-input
        section = "0. Live WhatsApp check on the number box"
        print(f"\n== {section}")
        app.tab("chat")
        box = app.d.find_element(By.ID, "newPhone")

        def typed(v, wait=0.6):
            box.clear(); box.send_keys(v); time.sleep(wait)
            return app.d.find_element(By.ID, "numCheck").text

        check("partial number -> 'keep typing'", has(typed("0341"), "keep typing"))
        check("too long -> 'invalid number'", has(typed("030000000009"), "invalid"))
        check("landline -> 'no WhatsApp'", has(typed("051-1234567"), "landline"))
        res = typed(args.wa_number or "03000000000", 6)
        check("complete mobile -> WhatsApp verdict shown before sending",
              any(has(res, w) for w in ("on whatsapp", "not on whatsapp", "not checked", "couldn't verify")), res,
              app.shot("live whatsapp check"))
        box.clear()

        section = "1. Voice / photo / local units / same as last time"
        print(f"\n== {section}")
        app.customer(SAMPLE_CUSTOMER)
        if args.voice:
            r = app.send_file(args.voice)
            check("real voice note understood (asks about last-time milk)", has(r, "olper") or has(r, "pichli"), r)
        else:
            r = app.send("2 kg chawal, dedh dozen anday, aur wohi doodh jo pichli baar liya tha.")
            check("'wohi doodh jo pichli baar' resolved from history -> confirm Olper's", has(r, "olper") and has(r, "same"), r)
        r = app.send("haan")
        check("Olper's out of stock -> Tarang offered, Rs 20 cheaper", has(r, "out of stock", "tarang", "20"), r)
        r = app.send("haan")
        check("rice resolved to Super Kernel from history (no question asked)", has(r, "super kernel"), r)
        check("dedh dozen -> 1.5 dozen = Rs 540", has(r, "1.5 dozen", "540"), r)
        check("total Rs 1,450 computed in code", has(r, "1,450"), r)
        r = app.send("haan")
        oid = app.order_id(r)
        check("order confirmed with receipt link", has(r, "confirmed") and oid, r, app.shot("order confirmed"))
        o = app.api(f"/api/orders/{oid}")["order"] if oid else {}
        check("order status is 'new' after confirmation", o.get("status") == "new", o.get("status"))

        tr = app.api("/api/traces?phone=" + SAMPLE_CUSTOMER)
        ext = next((t for t in tr if t["step"] == "4. extracted JSON"), None)
        items = (ext or {}).get("payload", {}).get("items", [])
        check("extracted JSON has item/quantity/unit/brand/confidence",
              items and all(all(k in i for k in ("item", "quantity", "unit", "brand", "confidence")) for i in items), items)
        check("language detected and logged", any(t["step"] == "3. language detection" and t["payload"].get("language") for t in tr))
        check("real token counts logged", any(t["tokens_in"] > 0 and t["tokens_out"] > 0 for t in tr))

        app.customer("+92-300-5550001")
        r = app.send_file(os.path.join(FIX, "handwritten_list.png"))
        check("photo list: 3 kg sugar read", has(r, "3 kg", "sugar"), r, app.shot("photo list"))
        check("photo list: 'anday 1 darjan' -> 1 dozen eggs", has(r, "1 dozen", "eggs"), r)
        check("photo list: 'do paao' sella -> 0.5 kg Sella", has(r, "0.5 kg", "sella"), r)
        r = app.answer_until_confirmed(r)
        check("photo order confirmed", has(r, "confirmed"), r)

        # =========================================================== 2. stock, edits
        section = "2. Post-confirmation edits (before / after packed)"
        print(f"\n== {section}")
        app.customer(SAMPLE_CUSTOMER)
        before = {p["sku"]: float(p["stock"]) for p in app.api("/api/board")["products"]}
        r = app.send("Make the rice 5 kg and remove the eggs.")
        check("edit issues highlighted v2", has(r, "v2"), r)
        check("rice line updated to 5 kg = Rs 1,600 (was 2 kg)", has(r, "5 kg", "1,600", "was 2 kg"), r)
        check("eggs line removed", has(r, "removed") and has(r, "eggs"), r)
        o = app.api(f"/api/orders/{oid}")
        tarang = next((l for l in o["order"]["lines"] if l["sku"] == "MILK-02"), {})
        check("unaffected line untouched (Tarang not marked changed)", tarang and not tarang.get("changed"), tarang)
        check("total recalculated to Rs 1,870", float(o["order"]["total"]) == 1870, o["order"]["total"])
        stock = {p["sku"]: float(p["stock"]) for p in app.api("/api/board")["products"]}
        check("stock adjusted only for edited lines: Basmati -3 kg, Eggs +1.5 dozen, Tarang unchanged",
              stock["RICE-01"] == before["RICE-01"] - 3 and stock["EGG-01"] == before["EGG-01"] + 1.5
              and stock["MILK-02"] == before["MILK-02"], {"before": before, "after": stock})

        # receipt preview
        app.d.find_element(By.CSS_SELECTOR, "#curOrder [data-rcpt]").click()
        app.wait(EC.visibility_of_element_located((By.ID, "rcpt")), 10)
        time.sleep(1.5)
        src = app.d.find_element(By.ID, "rcptFrame").get_attribute("src")
        check("receipt preview opens (English, latest v2)", "lang=en" in src, src, app.shot("receipt preview v2 en"))
        app.d.find_element(By.CSS_SELECTOR, "#rcptLang [data-l=ur]").click(); time.sleep(1)
        Select(app.d.find_element(By.ID, "rcptVer")).select_by_value("1"); time.sleep(1.5)
        src = app.d.find_element(By.ID, "rcptFrame").get_attribute("src")
        check("receipt preview switches to Urdu + v1", "lang=ur" in src and "v=1" in src, src, app.shot("receipt preview v1 urdu"))
        app.d.find_element(By.ID, "rcptX").click()
        for lang in ("en", "ur"):
            b = requests.get(f"{app.url}/invoice/{oid}.pdf?lang={lang}&dl=1", timeout=30)
            check(f"PDF invoice downloads ({lang})", b.content[:4] == b"%PDF" and len(b.content) > 5000, len(b.content))
            open(os.path.join(OUT, "downloads", f"invoice_{oid}_{lang}.pdf"), "wb").write(b.content)

        # QR invoice verification (what a phone sees after scanning the QR on each invoice version)
        vers = app.api(f"/api/orders/{oid}")["versions"]
        urls = {v["version"]: v["verify_url"] for v in vers}
        check("every invoice version has its own unique QR verify link", len(set(urls.values())) == len(vers) >= 2, urls)
        path = lambda u: app.url + "/verify/" + u.rsplit("/verify/", 1)[1]
        app.d.get(path(urls[1])); time.sleep(1)
        body = app.d.find_element(By.TAG_NAME, "body").text
        check("scanning OLD invoice v1 -> genuine + 'updated invoice available v2'",
              has(body, "genuine invoice", "updated invoice available", "v2"), body[:300], app.shot("qr verify old v1"))
        app.d.get(path(urls[max(urls)])); time.sleep(1)
        body = app.d.find_element(By.TAG_NAME, "body").text
        check("scanning latest invoice -> 'this is the latest version' + order status",
              has(body, "genuine invoice", "latest version", "order status"), body[:300], app.shot("qr verify latest"))
        app.d.get(app.url + "/verify/not-a-real-code"); time.sleep(1)
        check("fake QR code -> 'invoice not recognised'", has(app.d.find_element(By.TAG_NAME, "body").text, "not recognised"))
        app.d.get(app.url); app.wait(lambda d: d.find_elements(By.CSS_SELECTOR, "#custSel option"), 20); time.sleep(1)

        # owner marks packed
        app.tab("dash")
        app.wait(lambda d: d.find_elements(By.CSS_SELECTOR, f".ocard[data-id='{oid}'] [data-act=packed]"), 15)
        app.d.find_element(By.CSS_SELECTOR, f".ocard[data-id='{oid}'] [data-act=packed]").click()
        app.wait(lambda d: d.find_elements(By.CSS_SELECTOR, f".col[data-st=packed] .ocard[data-id='{oid}']"), 15)
        check("owner one-tap: order moved to Packed column", True, "", app.shot("dashboard packed"))
        app.customer(SAMPLE_CUSTOMER)
        r = app.send("Deliver tomorrow instead.")
        check("edit after packed: customer warned, not silently edited", has(r, "pack"), r)
        o = app.api(f"/api/orders/{oid}")["order"]
        check("packed order unchanged (delivery still today, version 2)", o["delivery"] == "today" and o["version"] == 2, o)
        check("owner alerted in decision queue (packed_edit)", any(d["kind"] == "packed_edit" for d in app.decisions()))

        # =========================================================== 3. risky
        section = "3. Risky & edge-case messages"
        print(f"\n== {section}")
        r = app.send("500 kg cheeni bhej dein")
        check("quantity sanity: 'did you mean 5 kg?'", has(r, "500 kg") and has(r, "5 kg"), r)
        r = app.send("haan")
        check("after 'haan' order uses 5 kg (Rs 775)", has(r, "5 kg", "775"), r)
        app.send("nahi")  # cancel this test order

        app.customer("+92-300-5550002")
        app.send("3 kg cheeni")
        r = app.send("3 kg cheeni")
        check("duplicate within 2 minutes flagged", has(r, "dobara"), r, app.shot("duplicate"))

        app.customer("+92-333-0000002")
        r = app.send("Rs 18,000 ka saman udhaar pe chahiye")
        check("new number Rs 18,000 credit -> owner approval", has(r, "approval"), r)
        check("decision queue has new_credit", any(d["kind"] == "new_credit" for d in app.decisions()))

        app.customer(SAMPLE_CUSTOMER)
        r = app.send("Kal wale anday kharab niklay thay")
        check("complaint routed to owner", has(r, "owner"), r)
        check("decision queue has complaint", any(d["kind"] == "complaint" for d in app.decisions()))

        app.customer("+92-300-5550003")
        r = app.send("2 anday")
        check("unit conflict '2 anday' -> asks pieces vs dozen (one question)", has(r, "adad", "dozen"), r)

        # owner approves the credit request in one tap
        app.tab("dash")
        card = app.wait(lambda d: [c for c in d.find_elements(By.CSS_SELECTOR, ".dec.new_credit")], 15)[0]
        app.shot("decision queue")
        card.find_element(By.CSS_SELECTOR, "[data-a=approve]").click()
        time.sleep(2.5)
        chat = app.api("/api/chat/" + "+92-333-0000002")
        check("one-tap approve -> customer notified", any(m["direction"] == "out" and "approve" in (m["body"] or "").lower() for m in chat),
              [m["body"] for m in chat][-1:])

        # =========================================================== 4. outputs
        section = "4. Outputs: invoice, WhatsApp, stock, ledger, trace"
        print(f"\n== {section}")
        app.d.find_element(By.CSS_SELECTOR, f".ocard[data-id='{oid}']").click()
        app.wait(EC.visibility_of_element_located((By.CSS_SELECTOR, "#modal .wa-preview")), 10)
        wa = app.d.find_element(By.CSS_SELECTOR, "#modal .wa-preview").text
        check("WhatsApp confirmation text shown", has(wa, f"order #{oid}", "total"), wa, app.shot("whatsapp confirmation"))
        app.d.find_element(By.ID, "modalX").click()
        st = requests.get(app.url + "/export/stock.csv", timeout=30)
        open(os.path.join(OUT, "downloads", "stock.csv"), "wb").write(st.content)
        check("stock sheet export has updated stock (RICE-01 = 40)", "RICE-01,Super Kernel Basmati Rice,40," in st.text, st.text[:300])
        lg = requests.get(app.url + "/export/ledger.csv", timeout=30)
        open(os.path.join(OUT, "downloads", "ledger.csv"), "wb").write(lg.content)
        check("sales & credit ledger export has totals and Sample Customer's balance",
              "TOTAL SALES" in lg.text and "Sample Customer" in lg.text and "ON CREDIT" in lg.text, lg.text[-300:])
        low = [p for p in app.api("/api/board")["products"] if p["alert"]]
        check("low/out-of-stock alerts present (Olper's out)", any(p["sku"] == "MILK-01" and p["alert"] == "out" for p in low), low)
        # live 3D stock shelf + restock + validation
        app.tab("dash")
        app.d.execute_script("document.querySelector('.stock').scrollIntoView()"); time.sleep(1.5)
        prods = app.api("/api/board")["products"]
        names = app.js("return [...document.querySelectorAll('#tower .shelf-name small')].map(b=>b.textContent)")
        check("3D shelf has one labelled bin per product", sorted(names) == sorted(p["sku"] for p in prods), names)
        pct = app.js("return [...document.querySelectorAll('#tower .shelf-pct')].map(x=>x.textContent)")
        check("out-of-stock bin is marked OUT on the shelf", "OUT" in pct, pct, app.shot("3d stock shelf"))
        check("legend and filter counts shown",
              app.d.find_element(By.ID, "fOut").text == str(sum(p["alert"] == "out" for p in prods)) and
              "Reorder level" in app.d.find_element(By.CSS_SELECTOR, ".shelf-legend").text)
        before_s = next(p["stock"] for p in prods if p["sku"] == "SUG-01")
        bad = requests.post(app.url + "/api/stock/SUG-01", json={"stock": -5}, timeout=10)
        check("negative stock rejected", bad.status_code == 400, bad.text)
        app.js("openStock('SUG-01')"); time.sleep(1)
        app.d.find_element(By.ID, "rsQty").send_keys("10"); app.d.find_element(By.ID, "rsBtn").click(); time.sleep(0.6)
        badges = app.js("return [...document.querySelectorAll('#tower .shelf-delta')].map(e=>e.textContent)")
        check("restock animates on the shelf with a '+10 kg restocked' badge", any("+10 kg restocked" in b for b in badges), badges)
        time.sleep(1.4)
        after_s = next(p["stock"] for p in app.api("/api/board")["products"] if p["sku"] == "SUG-01")
        hist = app.d.find_element(By.CSS_SELECTOR, ".stock-hist").text
        check("+ Restock adds stock (+10 kg) and shows in history", float(after_s) == float(before_s) + 10 and "restock" in hist,
              {"before": before_s, "after": after_s}, app.shot("restock popup"))
        app.d.find_element(By.ID, "modalX").click()

        # stock & sales PDF report
        rp = requests.get(app.url + "/report/stock-sales.pdf?dl=1", timeout=60)
        open(os.path.join(OUT, "downloads", "stock_sales_report.pdf"), "wb").write(rp.content)
        try:
            import subprocess
            txt = subprocess.run(["pdftotext", "-layout", os.path.join(OUT, "downloads", "stock_sales_report.pdf"), "-"],
                                 capture_output=True, text=True, timeout=30).stdout
        except OSError:
            txt = ""
        check("stock & sales PDF report generated", rp.content[:4] == b"%PDF", len(rp.content))
        if txt:
            check("report has stock table, sales records with customer/items/qty/price, by-customer and by-item",
                  all(w in txt for w in ("Current stock", "Sales records", "Sample Customer", "Unit price", "Quantity",
                                         "Sales by customer", "Sales by item", "Super Kernel Basmati Rice")), txt[:400])

        app.tab("trace")
        time.sleep(1.5)
        txt = app.d.find_element(By.ID, "traceList").text
        check("trace view shows pipeline steps, JSON, risk flags, tokens",
              has(txt, "extracted json", "language detection", "risk", "tok"), txt[:200], app.shot("trace view"))

        # =========================================================== 5. add item, zoom & scroll, edge cases
        section = "5. Add new item, shelf zoom / scroll, edge cases"
        print(f"\n== {section}")
        app.tab("dash")
        app.d.execute_script("document.querySelector('.stock').scrollIntoView()"); time.sleep(1)
        n0 = len(app.api("/api/board")["products"])
        app.d.find_element(By.ID, "addItemBtn").click(); time.sleep(0.6)
        app.d.find_element(By.ID, "itemSave").click(); time.sleep(0.4)
        errs = app.js("return [...document.querySelectorAll('#itemForm .err[data-for]')].map(e=>e.textContent).filter(Boolean)")
        check("add-item form blocks empty submit with field errors", len(errs) >= 4, errs)
        fld = lambda n: app.d.find_element(By.CSS_SELECTOR, f"#itemForm [name={n}]")
        fld("name").send_keys("Test Milkpak (1L Pack)"); Select(fld("unit")).select_by_value("pack")
        fld("price").send_keys("300"); fld("stock").send_keys("18"); fld("aliases").send_keys("milkpak")
        app.d.find_element(By.ID, "itemSave").click(); time.sleep(0.9)
        prods = app.api("/api/board")["products"]
        new = next((p for p in prods if p["name"] == "Test Milkpak (1L Pack)"), None)
        badges = app.js("return [...document.querySelectorAll('#tower .shelf-delta')].map(e=>e.textContent)")
        check("new item saved, gets a bin on the shelf and a 'New item added' animation badge",
              new and len(prods) == n0 + 1 and "New item added" in badges, {"sku": new and new["sku"], "badges": badges},
              app.shot("new item added"))
        time.sleep(1.5)
        check("new item appears in the stock table", bool(app.d.find_elements(By.CSS_SELECTOR, f"#stockTbl tr[data-sku='{new['sku']}']")))
        dup = requests.post(app.url + "/api/products", json={"name": "test milkpak (1l pack)", "unit": "pack", "price": 1, "stock": 1}, timeout=10)
        bad = requests.post(app.url + "/api/products", json={"name": "X item", "unit": "litre", "price": -5, "stock": "abc",
                                                              "bulk_min": 10, "bulk_price": 900}, timeout=10).json()
        check("duplicate name and invalid unit/price/stock are rejected", dup.status_code == 400 and
              {"unit", "price", "stock"} <= set(bad.get("errors", {})), [dup.text[:120], bad])
        app.customer("+92-300-5550004")
        r = app.send("2 milkpak bhej dein")
        check("chat bot can sell the new item right away", has(r, "test milkpak"), r)
        app.send("haan")
        rm = requests.delete(f"{app.url}/api/products/{new['sku']}", timeout=10)
        check("an item that is in an order can't be removed (409)", rm.status_code == 409, rm.text[:150])
        tmp = requests.post(app.url + "/api/products", json={"name": "Temp Remove Me", "unit": "kg", "price": 50, "stock": 5}, timeout=10).json()
        rm2 = requests.delete(f"{app.url}/api/products/{tmp['sku']}", timeout=10)
        check("an unused item can be removed", rm2.status_code == 200, rm2.text[:150])

        for i, nm in enumerate(["Daal Chana", "Daal Masoor", "Cooking Oil (5L)", "Atta (10kg)", "Tapal Tea (450g)",
                                "Shan Salt (800g)", "Bread Large", "Habib Ghee (1kg)", "Besan"]):
            requests.post(app.url + "/api/products", json={"name": nm, "unit": ["kg", "pack", "piece"][i % 3],
                                                           "price": 90 + i * 40, "stock": 12 + i * 3}, timeout=10)
        app.tab("dash"); app.d.execute_script("document.querySelector('.stock').scrollIntoView()"); time.sleep(4)
        overlap_js = """const r=document.querySelector('#tower').getBoundingClientRect();
          const els=[...document.querySelectorAll('#tower .shelf-name')].filter(e=>e.style.display!=='none' && getComputedStyle(e).visibility!=='hidden').map(e=>e.getBoundingClientRect());
          let o=0; for(let i=0;i<els.length;i++) for(let j=i+1;j<els.length;j++){const a=els[i],b=els[j]; if(a.left<b.right-2&&b.left<a.right-2&&a.top<b.bottom&&b.top<a.bottom) o++;}
          return {shown: els.length, overlaps: o, outside: els.filter(b=>b.left<r.left-1||b.right>r.right+1).length}"""
        lbl = app.d.find_element(By.ID, "zoomLbl").text
        sc_on = not app.js("return document.querySelector('#shelfScroll').classList.contains('off')")
        ov = app.js(overlap_js)
        check("big catalog auto-zooms with a scroll bar, labels readable (no overlap, inside frame)",
              lbl.startswith("Auto") and sc_on and ov["overlaps"] == 0 and ov["outside"] == 0, {"zoom": lbl, "scroll": sc_on, **ov},
              app.shot("auto zoom 16 items"))
        app.d.find_element(By.ID, "zoomIn").click(); time.sleep(0.6)
        app.js("const s=document.querySelector('#shelfScroll'); s.scrollLeft=s.scrollWidth"); time.sleep(0.8)
        last = app.api("/api/board")["products"][-1]["sku"]
        seen = app.js("return [...document.querySelectorAll('#tower .shelf-name')].filter(e=>e.style.display!=='none').map(e=>e.querySelector('small').textContent)")
        check("zoom in + scroll bar to the end shows the last item", last in seen and app.js(overlap_js)["overlaps"] == 0, seen,
              app.shot("zoomed and scrolled"))
        for _ in range(8):
            app.d.find_element(By.ID, "zoomOut").click()
        time.sleep(0.8)
        check("zooming all the way out shows every item without overlapping labels",
              app.d.find_element(By.ID, "zoomLbl").text == "100%" and app.js(overlap_js)["overlaps"] == 0, app.js(overlap_js),
              app.shot("zoomed out all"))
        app.d.find_element(By.ID, "zoomFit").click(); time.sleep(0.5)
        check("Fit returns to automatic size", app.d.find_element(By.ID, "zoomLbl").text.startswith("Auto"))
    except Exception as e:  # keep the report even if something crashes
        check("suite ran without crashing", False, repr(e), app.shot("crash"))
    finally:
        app.d.quit()
        requests.post(app.url + "/api/whatsapp/mode", json={"dry_run": False}, timeout=10)

    write_report(time.time() - t0)


def write_report(secs):
    ok = sum(1 for r in results if r[2])
    rows, cur = [], None
    for sec, name, good, detail, shot in results:
        if sec != cur:
            rows.append(f"<tr class=sec><td colspan=3>{html.escape(sec)}</td></tr>")
            cur = sec
        img = f"<a href='{shot}' target=_blank><img src='{shot}'></a>" if shot else ""
        rows.append(f"<tr class={'ok' if good else 'bad'}><td>{'✅' if good else '❌'}</td><td>{html.escape(name)}"
                    f"{'' if good else '<pre>' + html.escape(detail) + '</pre>'}</td><td>{img}</td></tr>")
    page = f"""<!doctype html><meta charset=utf-8><title>E2E Test Report</title>
<style>body{{font-family:system-ui;margin:24px;background:#0d1430;color:#e8ecff}}table{{border-collapse:collapse;width:100%}}
td{{padding:6px 10px;border-bottom:1px solid #26305a;vertical-align:top}}.sec td{{background:#1b2a6b;font-weight:700}}
.bad td{{background:#3a1424}}img{{height:70px;border-radius:6px}}pre{{white-space:pre-wrap;color:#ffb3c0;margin:4px 0}}</style>
<h1>Kiryana Agent — E2E Selenium report</h1>
<p>{datetime.now():%Y-%m-%d %H:%M} · <b>{ok}/{len(results)} passed</b> · {secs:.0f}s</p><table>{''.join(rows)}</table>"""
    path = os.path.join(OUT, "report.html")
    open(path, "w", encoding="utf-8").write(page)
    print(f"\n{ok}/{len(results)} checks passed in {secs:.0f}s  ->  {path}")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
