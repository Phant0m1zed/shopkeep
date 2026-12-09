"""Conversation agent: one clear question at a time, never guess money-affecting details.
LLM (ai.py) only parses language; every number below is computed in code (engine.py)."""
import copy
import hashlib
import re
import time

from . import ai, db, engine as E, whatsapp
from .loader import norm_phone
from .rules import RULES

YES = {"haan", "han", "haa", "ha", "ji", "jee", "g", "yes", "y", "ok", "okay", "theek", "thik", "sahi", "done",
       "confirm", "bilkul", "same", "chalega", "chalay", "kardo", "kar", "hanji", "yup", "sure", "👍"}
NO = {"nahi", "nai", "nahin", "na", "no", "nope", "cancel", "mat", "rehne", "nhi"}


# ================================================================ helpers

def trace(mid, phone, step, payload, meta=None):
    meta = meta or {}
    db.run("""INSERT INTO traces (message_id, phone, step, payload, tokens_in, tokens_out, ms)
              VALUES (%s,%s,%s,%s,%s,%s,%s)""",
           (mid, phone, step, db.J(payload), meta.get("tokens_in", 0), meta.get("tokens_out", 0), meta.get("ms", 0)))


def say(phone, text, order_id=None):
    db.run("INSERT INTO messages (phone, direction, kind, body, order_id) VALUES (%s,'out','text',%s,%s)",
           (phone, text, order_id))
    return text


def decision(kind, phone, order_id, summary, payload=None):
    r = db.run("""INSERT INTO decisions (kind, phone, order_id, summary, payload) VALUES (%s,%s,%s,%s,%s) RETURNING id""",
               (kind, phone, order_id, summary, db.J(payload or {})))
    return r["id"]


def get_state(phone):
    r = db.one("SELECT state FROM conversations WHERE phone=%s", (phone,))
    return r["state"] if r else {}


def set_state(phone, state):
    db.run("""INSERT INTO conversations (phone, state) VALUES (%s,%s)
              ON CONFLICT (phone) DO UPDATE SET state=EXCLUDED.state""", (phone, db.J(state)))


def customer(phone):
    c = db.one("SELECT * FROM customers WHERE phone=%s", (phone,))
    if not c:
        db.run("INSERT INTO customers (phone, name, type, is_new) VALUES (%s,%s,'unknown',true)", (phone, None))
        c = db.one("SELECT * FROM customers WHERE phone=%s", (phone,))
    for k in ("credit_limit", "balance"):
        c[k] = float(c[k] or 0)
    return c


def get_order(oid):
    return db.one("SELECT * FROM orders WHERE id=%s", (oid,))


def save_draft(oid, lines, **kw):
    sets = ", ".join(f"{k}=%s" for k in kw)
    db.run(f"UPDATE orders SET lines=%s, updated_at=now(){', ' + sets if sets else ''} WHERE id=%s",
           (db.J(lines), *kw.values(), oid))


def rs(x):
    x = float(x)
    return f"Rs {int(x):,}" if x == int(x) else f"Rs {x:,.2f}"


def tokens(text):
    return re.findall(r"[\w👍]+", (text or "").lower())


def yes_no(text):
    t = set(tokens(text))
    if t & NO:
        return "no"
    if t & YES:
        return "yes"
    return None


def first_number(text):
    m = re.search(r"\d+(?:\.\d+)?", text or "")
    return float(m.group(0)) if m else None  # words like 'do' ('kar do') are left to the LLM


def truthy(v):
    """LLM JSON sometimes returns booleans as strings ("false")."""
    return v is True or str(v).strip().lower() in ("true", "yes", "1")


def vocab():
    words = set()
    for p in E.products():
        words.update(p["aliases"])
        words.add(p["name"])
    return ", ".join(sorted(words))

# ================================================================ entry point

def handle(phone, kind="text", text=None, media=None, mime=None, media_path=None):
    t0 = time.time()
    phone = norm_phone(phone)
    sig = hashlib.sha256(media).hexdigest() if media else re.sub(r"\W+", " ", (text or "").lower()).strip()
    mid = db.run("""INSERT INTO messages (phone, direction, kind, body, media) VALUES (%s,'in',%s,%s,%s) RETURNING id""",
                 (phone, kind, text, media_path))["id"]
    cust = customer(phone)
    state = get_state(phone)
    trace(mid, phone, "1. received", {"kind": kind, "text": text, "media": media_path,
                                      "customer": {k: cust[k] for k in ("name", "type", "credit_limit", "balance", "is_new")}})

    # ---- duplicate guard (same order text/media within window)
    win = RULES["duplicate_window_seconds"]
    dup = db.one("""SELECT id, order_id, created_at FROM messages WHERE phone=%s AND direction='in' AND sig=%s
                    AND id<>%s AND created_at > now() - make_interval(secs => %s) ORDER BY id DESC LIMIT 1""",
                 (phone, sig, mid, win))
    if dup and sig:
        trace(mid, phone, "risk: duplicate", {"flag": "DUPLICATE_ORDER", "same_as_message": dup["id"],
                                              "order_id": dup["order_id"], "window_s": win})
        decision("duplicate", phone, dup["order_id"],
                 f"Same order sent again within {win // 60} minutes (msg #{dup['id']}). Not created twice.",
                 {"message_id": mid, "text": text})
        return finish(mid, phone, t0, [say(phone,
            "⚠️ Yeh wohi order hai jo aap ne abhi bheja tha — dobara nahi banaya. "
            "Agar yeh naya alag order hai to batayein, owner confirm kar dein ge.", dup["order_id"])])

    # ---- fast deterministic answer to a pending question (no LLM needed)
    pending = state.get("pending")
    if pending and kind == "text" and text and len(text) <= 40:
        ans = parse_answer(pending, text)
        if ans is not None:
            trace(mid, phone, "2. answer parsed (code)", {"question": pending.get("type"), "answer": ans})
            return finish(mid, phone, t0, resolve(phone, cust, state, pending, ans, mid))

    # ---- LLM language layer
    ctx = build_context(phone, state)
    try:
        data, meta = ai.extract(text=text, media=media, mime=mime, vocab=vocab(), context=ctx)
    except Exception as e:
        trace(mid, phone, "error: llm", {"error": str(e)})
        return finish(mid, phone, t0, [say(phone, "Maazrat, message samajh nahi aaya. Dobara bhej dein?")])
    trace(mid, phone, "2. speech-to-text / OCR" if media else "2. text in", {"transcript": data.get("transcript")}, meta)
    trace(mid, phone, "3. language detection", {"language": data.get("language")})
    trace(mid, phone, "4. extracted JSON", {"intent": data.get("intent"), "items": [
        {k: it.get(k) for k in ("item", "quantity", "unit", "brand", "confidence", "quantity_raw", "item_en",
                                 "refers_to_last_order")} for it in data.get("items") or []],
        "edits": data.get("edits"), "payment": data.get("payment"), "credit_amount": data.get("credit_amount"),
        "repeat_last_order": data.get("repeat_last_order")})
    if media and data.get("transcript"):
        db.run("UPDATE messages SET body=%s WHERE id=%s", (data["transcript"], mid))

    intent = str(data.get("intent") or "other").strip().lower()
    items = [i for i in (data.get("items") or []) if isinstance(i, dict) and (i.get("item") or i.get("item_en"))]
    data["items"] = items
    data["edits"] = [e for e in (data.get("edits") or []) if isinstance(e, dict) and e.get("action")]

    if pending and intent in ("answer", "other", "greeting") and data.get("answer") is not None:
        ans = parse_answer(pending, str(data["answer"])) or str(data["answer"])
        return finish(mid, phone, t0, resolve(phone, cust, state, pending, ans, mid))

    if intent in ("complaint", "question", "price_dispute"):
        label = {"complaint": "Complaint", "question": "Question", "price_dispute": "Price dispute"}[intent]
        did = decision(intent, phone, None, f"{label} from "
                       f"{cust['name'] or phone}: {data.get('transcript') or text}", {"summary": data.get("summary")})
        trace(mid, phone, "risk: routed to owner", {"flag": intent.upper(), "decision_id": did})
        msg = {"complaint": "Maazrat chahte hain 🙏 Aap ki shikayat owner ko bhej di gayi hai, woh jald aap se rabta karein ge.",
               "price_dispute": "Aap ka bill/rate ka masla owner ko bhej diya hai — woh check kar ke jawab dein ge. Hum khud se raqam tabdeel nahi karte.",
               "question": "Yeh sawal main owner ko bhej raha hoon, woh jawab dein ge."}[intent]
        return finish(mid, phone, t0, [say(phone, msg)])

    draft = get_order(state["order_id"]) if state.get("order_id") else None
    if draft and draft["status"] == "needs_clarification" and (pending or {}).get("type") != "awaiting_owner" \
            and data["edits"] and (intent == "edit_order" or not items):
        return finish(mid, phone, t0, edit_draft(phone, cust, state, data["edits"], mid))
    if intent == "edit_order" or (data.get("edits") and not items):
        edits = data.get("edits") or []
        if not edits:
            return finish(mid, phone, t0, [say(phone, "Order mein kya tabdeeli karni hai? Saaf bata dein (e.g. 'rice 5 kg kar dein').")])
        if not edits_touch_open_order(phone, edits):
            # e.g. '12 kg basmati' while an order exists: not a change to it -> treat as a new order
            items = [{**e, "confidence": 0.9} for e in edits if e.get("action") in ("set_quantity", "add") and e.get("item")]
            data["items"] = items
            trace(mid, phone, "intent corrected (code)", {"from": "edit_order", "to": "new_order",
                                                         "reason": "edited items are not in the open order"})
        else:
            return finish(mid, phone, t0, edit_flow(phone, cust, edits, mid))

    if items or truthy(data.get("repeat_last_order")):
        db.run("UPDATE messages SET sig=%s WHERE id=%s", (sig, mid))
        return finish(mid, phone, t0, new_order_flow(phone, cust, state, data, mid))

    if data.get("credit_amount") and data.get("payment") == "credit":
        amt = float(data["credit_amount"])
        db.run("UPDATE messages SET sig=%s WHERE id=%s", (sig, mid))
        return finish(mid, phone, t0, credit_request(phone, cust, amt, None, mid, data.get("transcript") or text))

    if pending:
        return finish(mid, phone, t0, [say(phone, pending["question"])])
    return finish(mid, phone, t0, [say(phone, "Assalam o Alaikum! Apna order likh kar, voice note ya list ki photo bhej dein.")])


def finish(mid, phone, t0, replies):
    db.run("UPDATE messages SET order_id=COALESCE(order_id,(SELECT (state->>'order_id')::int FROM conversations WHERE phone=%s)) WHERE id=%s",
           (phone, mid))
    trace(mid, phone, "done", {"replies": replies, "latency_ms": int((time.time() - t0) * 1000)})
    return {"message_id": mid, "replies": replies}


def build_context(phone, state):
    parts = []
    if state.get("pending"):
        parts.append(f"Bot's pending question to customer: {state['pending']['question']}")
    o = db.one("SELECT * FROM orders WHERE phone=%s AND status IN ('new','packed') ORDER BY id DESC LIMIT 1", (phone,))
    if o:
        parts.append(f"Customer has a confirmed order #{o['id']} (status {o['status']}): " +
                     "; ".join(f"{l['display']} {l['name']}" for l in o["lines"] if not l.get("removed")))
    lo = E.last_order(phone)
    if lo:
        parts.append("Last order: " + "; ".join(f"{l.get('display') or E.fmt_qty(l['qty'])} {l['name']}" for l in lo["lines"]))
    return " | ".join(parts)

# ================================================================ new order

def raw_to_qty_unit(it):
    raw = it.get("quantity_raw")
    unit = E.norm_unit(it.get("unit"))
    # '2 anday' -> unit inferred from the item word is NOT a stated unit (unit conflict must be asked)
    if unit == "piece" and str(it.get("unit") or "").lower() not in ("piece", "pieces", "pc", "pcs", "adad"):
        unit = None
    qty = E.parse_quantity(raw, it.get("quantity"))
    rt = tokens(raw)
    if unit is None:  # unit word hidden in quantity words, e.g. 'paao', 'darjan'
        for w in rt:
            u = RULES["unit_words"].get(w)
            if u in ("paao", "dozen", "kg", "g"):
                unit = u
    if "paao" in rt and unit == "paao" and qty is None:
        qty = 1.0
    if qty is None and unit in ("paao", "dozen") and raw:
        qty = 1.0
    return qty, unit


def new_order_flow(phone, cust, state, data, mid):
    oid = state.get("order_id")
    order = get_order(oid) if oid else None
    if order and (state.get("pending") or {}).get("type") == "awaiting_owner":
        order = None  # that order waits for the owner; start a separate one
    last = E.last_order(phone)
    if truthy(data.get("repeat_last_order")) and not last and not data.get("items"):
        return [say(phone, "Aap ka pichla order hamare record mein nahi mila. Apni list bhej dein please.")]
    if not order or order["status"] != "needs_clarification":
        payment = data.get("payment")
        r = db.run("""INSERT INTO orders (phone, status, payment) VALUES (%s,'needs_clarification',%s) RETURNING id""",
                   (phone, payment or ("credit" if cust["credit_limit"] > 0 else "cash")))
        oid = r["id"]
        lines, state = [], {"order_id": oid, "flags": {}}
    else:
        lines = order["lines"]
    before = len(lines)
    state.setdefault("flags", {})
    if data.get("payment"):
        db.run("UPDATE orders SET payment=%s WHERE id=%s", (data["payment"], oid))

    if truthy(data.get("repeat_last_order")) and last:
        for l in last["lines"]:
            if l.get("removed"):
                continue
            lines.append(draft_line({"item": l["name"], "item_en": l["name"], "confidence": 1}, l["sku"],
                                    l["qty"], l["unit"], from_last=True, last_group=True))
        state["flags"]["repeat_whole"] = True

    unknown = []
    for it in data.get("items") or []:
        qty, unit = raw_to_qty_unit(it)
        if truthy(it.get("refers_to_last_order")) and last:
            m = E.match(it.get("item"), it.get("item_en"), it.get("brand"), phone)
            cands = set(m["candidates"])
            prev = next((l for l in last["lines"] if l["sku"] in cands), None)
            if prev:
                lines.append(draft_line(it, prev["sku"], qty if qty is not None else prev["qty"],
                                        unit if qty is not None else prev["unit"], from_last=True,
                                        sell_as=None if qty is not None else prev.get("sell_as"),
                                        pieces=None if qty is not None else prev.get("pieces")))
                trace(mid, phone, "5. memory: same as last time", {"item": it.get("item"), "resolved": prev["sku"],
                                                                    "qty": prev["qty"]})
                continue
        m = E.match(it.get("item"), it.get("item_en"), it.get("brand"), phone, qty or 1)
        trace(mid, phone, "6. item matching", {"item": it.get("item"), **m})
        if m["status"] == "none":
            unknown.append(it.get("item"))
            continue
        dl = draft_line(it, m["sku"], qty, unit, candidates=m["candidates"] if m["status"] == "ambiguous" else None,
                        match_reason=m["reason"])
        dl["brand_missing"] = m.get("brand_missing")
        lines.append(dl)

    # duplicate inside the open draft (same items re-sent while we are still asking questions)
    new_lines = lines[before:]
    if before and new_lines:
        old_sig = {(l.get("sku") or "?", l.get("qty_in"), l.get("unit_in")) for l in lines[:before] if not l.get("removed")}
        if all((l.get("sku") or "?", l.get("qty_in"), l.get("unit_in")) in old_sig for l in new_lines):
            trace(mid, phone, "risk: duplicate", {"flag": "DUPLICATE_ORDER", "same_as_order": oid, "in_draft": True})
            decision("duplicate", phone, oid, f"Same items sent again while order #{oid} is open — not added twice.", {})
            pend = (state.get("pending") or {}).get("question")
            return [say(phone, "⚠️ Yeh items pehle se is order mein hain — dobara nahi daale." +
                        (f"\n{pend}" if pend else ""), oid)]
    # duplicate by content (same items as an order of this phone in the window)
    sigset = sorted((l.get("sku") or "?", l.get("qty_in")) for l in lines)
    recent = db.q("""SELECT id, lines FROM orders WHERE phone=%s AND id<>%s AND status<>'cancelled'
                     AND created_at > now() - make_interval(secs => %s)""", (phone, oid, RULES["duplicate_window_seconds"]))
    for o in recent:
        if sorted((l.get("sku") or "?", l.get("qty_in")) for l in o["lines"]) == sigset and sigset:
            db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
            set_state(phone, {})
            trace(mid, phone, "risk: duplicate", {"flag": "DUPLICATE_ORDER", "same_as_order": o["id"]})
            decision("duplicate", phone, o["id"], f"Duplicate of order #{o['id']} within 2 minutes — not created twice.", {})
            return [say(phone, f"⚠️ Yeh order #{o['id']} jaisa hi hai jo abhi aaya tha — dobara nahi banaya.", o["id"])]

    replies = []
    if unknown:
        replies.append(say(phone, "Yeh cheezein hamare paas nahi hain: " + ", ".join(u for u in unknown if u) + ".", oid))
    if not any(not l.get("removed") for l in lines):
        db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
        set_state(phone, {})
        return replies or [say(phone, "Order samajh nahi aaya. Item aur miqdaar likh kar bhej dein (e.g. '2 kg cheeni').")]
    save_draft(oid, lines)
    state["order_id"] = oid
    return replies + advance(phone, cust, state, mid)


def _conf(v):
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return {"high": 0.9, "medium": 0.6, "low": 0.3}.get(str(v).lower(), 0.5)


def draft_line(it, sku, qty, unit, from_last=False, candidates=None, sell_as=None, pieces=None,
               last_group=False, match_reason=None):
    return {"id": hashlib.md5(f"{sku}{time.time_ns()}".encode()).hexdigest()[:8], "raw_item": it.get("item"),
            "brand": it.get("brand"), "confidence": _conf(it.get("confidence")), "sku": sku,
            "candidates": candidates, "qty_in": qty, "unit_in": unit, "from_last": from_last,
            "last_group": last_group, "sell_as_in": sell_as, "pieces_in": pieces, "flags": [],
            "match_reason": match_reason}

# ================================================================ validation -> next question

def price_drafts(lines, cust):
    """Convert draft lines to priced lines where possible. Returns first issue or None."""
    prods = {p["sku"]: p for p in E.products()}
    live = [l for l in lines if not l.get("removed")]
    for i, a in enumerate(live):  # unit/quantity conflict: same item twice in one order ('2 anday' vs '2 dozen anday')
        for b in live[i + 1:]:
            if a.get("sku") and a.get("sku") == b.get("sku") and "pair_ok" not in a["flags"] + b["flags"]:
                da = f"{E.fmt_qty(a['qty_in']) if a.get('qty_in') is not None else '?'} {a.get('unit_in') or a.get('raw_item') or ''}".strip()
                db_ = f"{E.fmt_qty(b['qty_in']) if b.get('qty_in') is not None else '?'} {b.get('unit_in') or b.get('raw_item') or ''}".strip()
                nm = prods[a["sku"]]["name"]
                return {"type": "pair_conflict", "line": a["id"], "other": b["id"],
                        "question": f"{nm} do dafa aaya hai: '{da}' aur '{db_}'. "
                                    f"Kaunsa sahi hai?\n1) {da}  2) {db_}  3) dono"}
    for l in lines:
        if l.get("removed"):
            continue
        if l.get("sku") is None or l.get("candidates"):
            opts = [prods[s] for s in l["candidates"]]
            q = l.get("qty_in") or 1
            listing = "\n".join(f"{i + 1}) {p['name']} — {rs(E.price_line(p, q)[0])}/{p['unit']}" for i, p in enumerate(opts))
            pre = f"'{l['brand_missing']}' hamare paas nahi hai. " if l.get("brand_missing") else ""
            return {"type": "choose", "line": l["id"], "options": [p["sku"] for p in opts],
                    "question": f"{pre}'{l['raw_item']}' kaunsa chahiye?\n{listing}\nNumber bata dein (ya 'nahi')."}
        p = prods.get(l["sku"])
        if l.get("sell_as_in") == "piece":
            conv = (l["pieces_in"] / RULES["dozen_size"], "piece", l["pieces_in"])
        else:
            if l.get("qty_in") is None or l["qty_in"] <= 0:
                return {"type": "ask_qty", "line": l["id"],
                        "question": f"{p['name']} kitna chahiye? ({p['unit']} mein bata dein)"}
            unit_in = l.get("unit_in")
            if unit_in is None and p["unit"] in ("pack", "piece") and not p.get("piece_price") and l["qty_in"] == int(l["qty_in"]):
                unit_in = p["unit"]  # only one way to sell it: '1 doodh' = 1 pack, '2 bread' = 2 pieces
            conv = E.to_catalog_unit(p, l["qty_in"], unit_in)
            if conv is None:
                n = E.fmt_qty(l["qty_in"])
                if p.get("piece_price") and l.get("unit_in") in (None, "piece"):
                    if l.get("unit_in") is None:
                        return {"type": "unit_conflict", "line": l["id"], "options": ["piece", p["unit"]],
                                "question": f"{n} {l['raw_item']} — matlab {n} adad ({rs(l['qty_in'] * p['piece_price'])}) "
                                            f"ya {n} {p['unit']} ({rs(E.price_line(p, l['qty_in'])[1])})?\n"
                                            f"1) {n} adad  2) {n} {p['unit']}"}
                return {"type": "unit_conflict", "line": l["id"], "options": [p["unit"]],
                        "question": f"{p['name']}: '{n} {l.get('unit_in') or ''}'".strip() +
                                    f" — kya {n} {p['unit']} chahiye? (Hum {p['unit']} mein bechte hain)"}
        qty, sell_as, pieces = conv
        if sell_as == "unit" and p["unit"] == "pack" and abs(qty - round(qty)) > 1e-9:
            return {"type": "ask_qty", "line": l["id"],
                    "question": f"{p['name']} poore pack mein aata hai — {E.fmt_qty(qty)} nahi ho sakta. Kitne pack chahiye?"}
        if sell_as == "piece" and abs(pieces - round(pieces)) > 1e-9:
            return {"type": "ask_qty", "line": l["id"], "question": f"{p['name']} kitne adad chahiye?"}
        l.update(qty=round(qty, 4), unit=p["unit"], sell_as=sell_as, pieces=pieces, name=p["name"])
        E.reprice(l, p)
        if l.get("from_last") and "last_ok" not in l["flags"] and not l.get("last_group"):
            return {"type": "confirm_last", "line": l["id"],
                    "question": f"Pichli baar: {l['display']} {p['name']}. Wohi same?"}
        s_unit, s_qty = ("piece", pieces) if sell_as == "piece" else (p["unit"], qty)
        sug = E.sanity(s_unit, s_qty, cust)
        if sug is not None and "sanity_ok" not in l["flags"]:
            word = "adad" if s_unit == "piece" else s_unit
            return {"type": "sanity", "line": l["id"], "suggest": sug, "suggest_unit": s_unit,
                    "question": f"Yeh {E.fmt_qty(s_qty)} {word} {p['name']} hai — kya aap ka matlab {E.fmt_qty(sug)} {word} tha?"}
        if p["stock"] < qty:
            subs = E.substitutes(p, qty)
            if subs:
                s = subs[0]
                diff = s["diff"]
                word = f"{rs(abs(diff))} sasta" if diff < 0 else (f"{rs(diff)} mehnga" if diff > 0 else "same price")
                per = f" per {p['unit']}"
                return {"type": "substitute", "line": l["id"], "sub": s["sku"],
                        "question": f"{p['name']} out of stock hai. {s['name']} {word}{per if diff else ''} hai "
                                    f"({rs(s['unit_price'])}/{p['unit']}). Chalega?"}
            if p["stock"] > 0:
                return {"type": "partial", "line": l["id"], "available": p["stock"],
                        "question": f"{p['name']} sirf {E.fmt_qty(p['stock'])} {p['unit']} available hai. Itna bhej dein?"}
            return {"type": "unavailable", "line": l["id"],
                    "question": f"{p['name']} out of stock hai aur koi substitute nahi. Is ke baghair order continue karein?"}
        if l.get("confidence", 1) < RULES["low_confidence"] and "conf_ok" not in l["flags"]:
            return {"type": "low_conf", "line": l["id"],
                    "question": f"Confirm kar dein: {l['display']} {p['name']}?"}
    return None


def advance(phone, cust, state, mid=None):
    oid = state["order_id"]
    order = get_order(oid)
    lines = order["lines"]
    if state.get("flags", {}).get("repeat_whole") and not state["flags"].get("repeat_ok"):
        lo = [l for l in lines if l.get("last_group")]
        if lo:
            price_drafts(lo, cust)
            summary = ", ".join(f"{l.get('display', E.fmt_qty(l['qty_in']))} {E.product(l['sku'])['name']}" for l in lo)
            issue = {"type": "confirm_repeat", "question": f"Pichli baar: {summary}. Same?"}
            save_draft(oid, lines)
            return ask(phone, state, issue, mid)
    issue = price_drafts(lines, cust)
    save_draft(oid, lines, total=E.order_total([l for l in lines if "amount" in l]))
    if issue:
        return ask(phone, state, issue, mid)
    live = [l for l in lines if not l.get("removed")]
    if not live:
        db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
        set_state(phone, {})
        return [say(phone, "Order mein koi item nahi bacha, is liye cancel kar diya.", oid)]
    total = E.order_total(live)
    pay = order["payment"]
    body = "\n".join(f"• {l['display']} {l['name']} @ {rs(l['unit_price'])} = {rs(l['amount'])}"
                     f"{'  (' + l['price_rule'] + ')' if l['price_rule'].startswith('bulk') else ''}" for l in live)
    issue = {"type": "final_confirm", "question": f"Aap ka order:\n{body}\nTotal: {rs(total)} ({pay})\n"
                                                  f"Delivery: {E.delivery_label(order['delivery'])}\nConfirm karein?"}
    return ask(phone, state, issue, mid)


def ask(phone, state, issue, mid=None):
    state["pending"] = issue
    set_state(phone, state)
    if mid:
        trace(mid, phone, "7. next question (one at a time)", {"type": issue["type"], "question": issue["question"]})
    return [say(phone, issue["question"], state.get("order_id"))]

# ================================================================ answers

def parse_answer(pending, text):
    t = pending["type"]
    yn = yes_no(text)
    num = first_number(text)
    if t == "choose":
        if num is not None and 1 <= num <= len(pending["options"]) and num == int(num):
            return {"choice": int(num) - 1}
        if yn == "no":
            return {"yn": "no"}
        low = text.lower()
        for i, sku in enumerate(pending["options"]):
            p = E.product(sku)
            if p and any(a in low for a in [w for w in p["name"].lower().split() if len(w) > 3] + p["aliases"]):
                return {"choice": i}
        return None
    if t == "edit_target":
        options = pending.get("options", [])
        if num is not None and 1 <= num <= len(options) and num == int(num):
            return {"choice": int(num) - 1}
        low = text.casefold()
        matches = [i for i, option in enumerate(options)
                   if option.get("name") and option["name"].casefold() in low]
        return {"choice": matches[0]} if len(matches) == 1 else None
    if t == "unit_conflict":
        toks = set(tokens(text))
        if toks & {"dozen", "darjan", "darjen"} or (num == 2 and len(pending["options"]) == 2):
            return {"unit": pending["options"][-1]}
        if toks & {"adad", "piece", "pieces", "anday", "anda", "eggs", "egg"} or (num == 1 and len(pending["options"]) == 2):
            return {"unit": "piece"}
        if yn == "yes" and len(pending["options"]) == 1:
            return {"unit": pending["options"][-1]}
        return None
    if t == "pair_conflict":
        if num in (1, 2, 3):
            return {"pick": int(num)}
        if set(tokens(text)) & {"dono", "both"}:
            return {"pick": 3}
        return None
    if t == "choose" and yn == "no":
        return {"yn": "no"}
    if t in ("ask_qty",):
        return {"qty": num} if num is not None else None
    if t == "sanity" and num is not None and yn != "yes":
        return {"qty": num}
    return {"yn": yn} if yn else None


def find_line(lines, lid):
    return next((l for l in lines if l["id"] == lid), None)


def resolve(phone, cust, state, pending, ans, mid):
    oid = state.get("order_id")
    order = get_order(oid) if oid else None
    if isinstance(ans, str):  # LLM free-text answer
        ans = parse_answer(pending, ans) or {"yn": yes_no(ans)}
    t = pending["type"]
    if t == "awaiting_owner":
        return [say(phone, "Aap ka order owner ki approval ke liye ruka hua hai. Jald update milega.", oid)]
    if not order:
        set_state(phone, {})
        return [say(phone, "Theek hai.")]
    if t == "edit_target":
        choice = ans.get("choice") if isinstance(ans, dict) else None
        options = pending.get("options", [])
        if choice is None or not 0 <= choice < len(options):
            return [say(phone, pending["question"], oid)]
        if order["version"] != pending.get("order_version"):
            set_state(phone, {})
            return [say(phone, "Order update ho chuka hai. Apni tabdeeli dobara bhej dein.", oid)]
        selected = options[choice]
        if not any(line.get("id") == selected["line_id"] and not line.get("removed")
                   for line in order["lines"]):
            set_state(phone, {})
            return [say(phone, "Woh order line ab maujood nahi. Apni tabdeeli dobara bhej dein.", oid)]
        edits = copy.deepcopy(pending["edits"])
        edits[pending["edit_index"]]["_target_line_id"] = selected["line_id"]
        set_state(phone, {})
        if not pending.get("owner_approved") and order["status"] in ("packed", "delivered"):
            return request_packed_edit(phone, order, edits, mid)
        return apply_edits(oid, edits, mid, owner_approved=pending.get("owner_approved", False),
                           expected_version=pending["order_version"])
    lines = order["lines"]
    l = find_line(lines, pending.get("line")) if pending.get("line") else None
    yn = ans.get("yn")
    note = []

    if t == "confirm_repeat":
        if yn == "yes":
            state["flags"]["repeat_ok"] = True
            for x in lines:
                if x.get("last_group"):
                    x["flags"].append("last_ok")
        elif yn == "no":
            for x in lines:
                if x.get("last_group"):
                    x["removed"] = True
            state["flags"]["repeat_ok"] = True
            note.append("Theek hai, pichla order nahi dala. Kya chahiye? Bata dein.")
        else:
            return [say(phone, pending["question"], oid)]
    elif t == "final_confirm":
        if yn == "yes":
            save_draft(oid, lines)
            return confirm(phone, cust, state, mid)
        if yn == "no":
            db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
            set_state(phone, {})
            return [say(phone, "Order cancel kar diya. Koi tabdeeli chahiye to naya message bhej dein.", oid)]
        return [say(phone, pending["question"], oid)]
    elif l is None:
        return [say(phone, pending["question"], oid)]
    elif t == "pair_conflict" and ans.get("pick"):
        other = find_line(lines, pending["other"])
        if ans["pick"] == 1:
            other["removed"] = True
        elif ans["pick"] == 2:
            l["removed"] = True
        else:
            l["flags"].append("pair_ok"); other["flags"].append("pair_ok")
    elif t == "choose" and yn == "no":
        l["removed"] = True
        note.append("Theek hai, yeh item nahi dala.")
    elif t == "choose" and "choice" in ans:
        l["sku"] = pending["options"][ans["choice"]]
        l["candidates"] = None
        l["match_reason"] = "customer chose"
    elif t == "ask_qty" and ans.get("qty") is not None:
        if ans["qty"] <= 0:
            l["removed"] = True
        else:
            l["qty_in"] = ans["qty"]
            if l.get("sell_as") == "piece" or l.get("sell_as_in") == "piece":
                l["unit_in"], l["sell_as_in"] = "piece", None
            elif l.get("unit_in") not in (None, "piece"):
                l["unit_in"] = E.product(l["sku"])["unit"]
    elif t == "unit_conflict" and ans.get("unit"):
        l["unit_in"] = ans["unit"]
    elif t == "confirm_last":
        if yn == "yes":
            l["flags"].append("last_ok")
        elif yn == "no":
            l["removed"] = True
            note.append(f"Theek hai, {E.product(l['sku'])['name']} nikal diya. Koi aur brand chahiye to bata dein.")
        else:
            return [say(phone, pending["question"], oid)]
    elif t == "sanity":
        if ans.get("qty") is not None:
            l["qty_in"] = ans["qty"]
            l["sell_as_in"] = None
            l["flags"].append("sanity_ok")
            if pending.get("suggest_unit") == "piece":
                l["unit_in"], l["pieces_in"] = "piece", None
            if E.sanity(pending.get("suggest_unit") or E.product(l["sku"])["unit"], ans["qty"], cust):
                decision("quantity_review", phone, oid, f"Customer confirmed large quantity {E.fmt_qty(ans['qty'])} of {l['sku']}", {})
        elif yn == "yes":
            l["qty_in"] = pending["suggest"]
            l["unit_in"] = pending.get("suggest_unit") or E.product(l["sku"])["unit"]
            l["sell_as_in"] = None
            l["flags"].append("sanity_ok")
        elif yn == "no":
            l["flags"].append("sanity_ok")
            decision("quantity_review", phone, oid,
                     f"Household customer insists on {l.get('display')} {l.get('name')} — please verify.", {})
        else:
            return [say(phone, pending["question"], oid)]
    elif t == "substitute":
        if yn == "yes":
            old = l["sku"]
            l["sku"] = pending["sub"]
            l["match_reason"] = f"substitute for {old}"
            l["substitute_for"] = old
        elif yn == "no":
            l["removed"] = True
        else:
            return [say(phone, pending["question"], oid)]
    elif t == "partial":
        if yn == "yes":
            l["qty_in"], l["unit_in"], l["sell_as_in"] = pending["available"], E.product(l["sku"])["unit"], None
        elif yn == "no":
            l["removed"] = True
        else:
            return [say(phone, pending["question"], oid)]
    elif t == "unavailable":
        if yn in ("yes", "no"):
            l["removed"] = True
            if yn == "no":
                db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
                set_state(phone, {})
                return [say(phone, "Order cancel kar diya.", oid)]
        else:
            return [say(phone, pending["question"], oid)]
    elif t == "low_conf":
        if yn == "yes":
            l["flags"].append("conf_ok")
        elif yn == "no":
            l["removed"] = True
        else:
            return [say(phone, pending["question"], oid)]
    else:
        return [say(phone, pending["question"], oid)]

    trace(mid, phone, "answer applied", {"question": t, "answer": ans})
    save_draft(oid, lines)
    state.pop("pending", None)
    return [say(phone, n, oid) for n in note] + advance(phone, cust, state, mid)

# ================================================================ confirmation & credit

def confirm(phone, cust, state, mid, owner_approved=False):
    oid = state["order_id"]
    order = get_order(oid)
    live = [l for l in order["lines"] if not l.get("removed")]
    for l in live:  # final stock re-check in code
        p = E.product(l["sku"])
        if p["stock"] < l["qty"]:
            state.pop("pending", None)
            return advance(phone, cust, state, mid)
    total = E.order_total(live)
    pay = order["payment"]
    if pay == "credit" and not owner_approved:
        thr = RULES["new_customer_credit_threshold"]
        if cust["is_new"] and total >= thr:
            return credit_request(phone, cust, total, oid, mid, f"order #{oid}")
        if cust["balance"] + total > cust["credit_limit"]:
            trace(mid, phone, "risk: credit limit", {"flag": "CREDIT_LIMIT", "balance": cust["balance"], "order": total,
                                                    "limit": cust["credit_limit"]})
            decision("credit_limit", phone, oid,
                     (f"{cust['name'] or phone}: balance {rs(cust['balance'])} + order {rs(total)} exceeds limit {rs(cust['credit_limit'])}"
                      if cust["credit_limit"] > 0 else f"{cust['name'] or phone} has no credit account but asks {rs(total)} on credit"),
                     {"total": total})
            ask(phone, state, {"type": "awaiting_owner", "question": "Owner approval pending"})
            msg = (f"Aap ki khata limit ({rs(cust['credit_limit'])}) se order zyada ho raha hai. "
                   if cust["credit_limit"] > 0 else "Aap ka udhaar khata abhi nahi khula. ")
            return [say(phone, msg + "Owner se approval le kar confirm karte hain.", oid)]
    clean = [{k: v for k, v in l.items() if k not in ("flags", "candidates", "qty_in", "unit_in", "sell_as_in",
                                                       "pieces_in", "last_group")} for l in live]
    for l in clean:
        l["changed"] = False
    with db.conn() as c:
        c.execute("""UPDATE orders SET status='new', version=1, lines=%s, total=%s, payment=%s, stock_applied=true,
                     updated_at=now() WHERE id=%s""", (db.J(clean), total, pay, oid))
        E.apply_stock(c, oid, clean, 1, f"order #{oid} confirmed")
        c.execute("""INSERT INTO order_versions (order_id, version, lines, total, delivery, changes)
                     VALUES (%s,1,%s,%s,%s,%s)""", (oid, db.J(clean), total, order["delivery"], db.J([])))
        E.ledger_entry(c, phone, oid, "sale", pay, total, "order confirmed")
        if cust["is_new"]:
            c.execute("UPDATE customers SET is_new=false WHERE phone=%s", (phone,))
    set_state(phone, {})
    if mid:
        trace(mid, phone, "8. confirmed (code: stock, billing, ledger)", {"order_id": oid, "total": total, "payment": pay})
    out = [say(phone, whatsapp_text(oid), oid)]
    whatsapp.queue_receipt(oid)  # receipt PDF -> customer's WhatsApp, only if it is a valid account
    return out


def credit_request(phone, cust, amount, oid, mid, what):
    trace(mid, phone, "risk: new-number credit", {"flag": "HIGH_VALUE_CREDIT_NEW_NUMBER", "amount": amount,
                                                   "threshold": RULES["new_customer_credit_threshold"], "is_new": cust["is_new"]})
    decision("new_credit", phone, oid, f"New number {phone} asks {rs(amount)} on credit ({what}). Approve?",
             {"amount": amount})
    if oid:
        st = get_state(phone)
        ask(phone, st, {"type": "awaiting_owner", "question": "Owner approval pending"})
    return [say(phone, f"Shukriya! {rs(amount)} ka udhaar order owner ki approval ke liye bhej diya hai. "
                       "Approve hote hi confirm kar dein ge.", oid)]


def whatsapp_text(oid, highlight=False):
    o = get_order(oid)
    cust = db.one("SELECT * FROM customers WHERE phone=%s", (o["phone"],))
    head = f"✅ Order #{oid} confirmed" if o["version"] <= 1 else f"✏️ Order #{oid} updated — v{o['version']}"
    rows = []
    for l in o["lines"]:
        if l.get("removed"):
            rows.append(f"❌ ~{l['display']} {l['name']}~ (removed)")
        elif l.get("changed"):
            prev = l.get("prev")
            was = f" (was {prev['display']})" if prev else " (new)"
            rows.append(f"✏️ *{l['display']} {l['name']} = {rs(l['amount'])}*{was}")
        else:
            rows.append(f"• {l['display']} {l['name']} = {rs(l['amount'])}")
    bal = f" | Khata balance: {rs(cust['balance'])}" if o["payment"] == "credit" and cust else ""
    return (f"{head}\n" + "\n".join(rows) + f"\nTotal: {rs(o['total'])} ({o['payment']}){bal}\n"
            f"Delivery: {E.delivery_label(o['delivery'])}\nInvoice: /invoice/{oid}.pdf")

# ================================================================ post-confirmation edits

def edit_draft(phone, cust, state, edits, mid):
    """Customer changes an order while we are still clarifying it (not yet confirmed)."""
    oid = state["order_id"]
    lines = get_order(oid)["lines"]
    done = []
    for e in edits:
        a = e.get("action")
        if a == "cancel_order":
            db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
            set_state(phone, {})
            return [say(phone, "Theek hai, order cancel kar diya.", oid)]
        if a == "change_delivery":
            db.run("UPDATE orders SET delivery=%s WHERE id=%s", (e.get("delivery") or "tomorrow", oid))
            done.append("delivery"); continue
        m = E.match(e.get("item"), e.get("item_en"), None, phone)
        tgt = next((l for l in lines if not l.get("removed") and l.get("sku") in set(m["candidates"] or [])), None)
        qty, unit = raw_to_qty_unit(e)
        if a == "remove" or (a == "set_quantity" and qty is not None and qty <= 0):
            if tgt:
                tgt["removed"] = True; done.append(f"removed {tgt.get('raw_item')}")
        elif a in ("set_quantity", "add") and tgt and qty:
            tgt.update(qty_in=qty + (tgt["qty_in"] or 0 if a == "add" else 0), unit_in=unit or tgt.get("unit_in"),
                       sell_as_in=None, pieces_in=None)
            tgt["flags"] = [f for f in tgt["flags"] if f != "sanity_ok"]
            done.append(f"{tgt.get('raw_item')} → {E.fmt_qty(tgt['qty_in'])}")
        elif a == "add" and m["status"] != "none":
            lines.append(draft_line(e, m["sku"], qty, unit,
                                    candidates=m["candidates"] if m["status"] == "ambiguous" else None))
            done.append(f"added {e.get('item')}")
    trace(mid, phone, "edit applied to open draft", {"order_id": oid, "changes": done})
    save_draft(oid, lines)
    state.pop("pending", None)
    out = [] if done else [say(phone, "Yeh tabdeeli order mein nahi mili.", oid)]
    return out + advance(phone, cust, state, mid)


def cancel_confirmed(oid, mid=None):
    o = get_order(oid)
    with db.conn() as c:
        if o["stock_applied"]:
            E.apply_stock(c, oid, o["lines"], -1, f"order #{oid} cancelled")
        E.ledger_entry(c, o["phone"], oid, "cancel", o["payment"], -float(o["total"]), "order cancelled")
        c.execute("UPDATE orders SET status='cancelled', updated_at=now() WHERE id=%s", (oid,))
    if mid:
        trace(mid, o["phone"], "order cancelled (code: stock restored, ledger reversed)", {"order_id": oid})
    return [say(o["phone"], f"❌ Order #{oid} cancel kar diya gaya. Stock aur khata wapas theek kar diye.", oid)]


def edit_flow(phone, cust, edits, mid):
    o = db.one("SELECT * FROM orders WHERE phone=%s AND status IN ('new','packed','delivered') AND history=false "
               "ORDER BY id DESC LIMIT 1", (phone,))
    if not o:
        return [say(phone, "Koi confirmed order nahi mila jis mein tabdeeli karni ho.")]
    if o["status"] in ("packed", "delivered"):
        return request_packed_edit(phone, o, edits, mid)
    if any(e.get("action") == "cancel_order" for e in edits):
        return cancel_confirmed(o["id"], mid)
    return apply_edits(o["id"], edits, mid)


def request_packed_edit(phone, order, edits, mid):
    desc = "; ".join(describe_edit(e) for e in edits)
    trace(mid, phone, "risk: edit after packed", {"flag": "EDIT_ON_PACKED_ORDER",
                                                   "order_id": order["id"], "edits": edits})
    decision("packed_edit", phone, order["id"],
             f"Order #{order['id']} is already {order['status']} — customer asks: {desc}",
             {"edits": edits, "version": order["version"]})
    return [say(phone, f"Aap ka order #{order['id']} pack ho chuka hai, is liye khud se change nahi kiya. "
                       "Owner ko bata diya hai — woh confirm karein ge.", order["id"])]


def edits_touch_open_order(phone, edits):
    o = db.one("SELECT * FROM orders WHERE phone=%s AND status IN ('new','packed','delivered') AND history=false "
               "ORDER BY id DESC LIMIT 1", (phone,))
    if not o:
        return False
    skus = {l["sku"] for l in o["lines"] if not l.get("removed")}
    for e in edits:
        if e.get("action") in ("change_delivery", "remove", "cancel_order"):
            return True
        m = E.match(e.get("item"), e.get("item_en"), None, phone)
        if set(m["candidates"] or []) & skus:
            return True
        if e.get("action") == "add" and m["status"] != "none":
            return True
    return False


def describe_edit(e):
    a = e.get("action")
    if a == "change_delivery":
        return f"deliver {e.get('delivery')}"
    return f"{a} {e.get('quantity_raw') or e.get('quantity') or ''} {e.get('unit') or ''} {e.get('item') or ''}".replace("  ", " ").strip()


def apply_edits(oid, edits, mid=None, owner_approved=False, expected_version=None):
    o = get_order(oid)
    phone = o["phone"]
    if expected_version is not None and o["version"] != expected_version:
        return [say(phone, "Order update ho chuka hai. Apni tabdeeli dobara bhej dein.", oid)]
    old_lines = [l for l in o["lines"] if not l.get("removed")]
    lines = copy.deepcopy(old_lines)
    for l in lines:
        l["changed"] = False
        l.pop("prev", None)
    delivery = o["delivery"]
    changes, problems = [], []
    prods = {p["sku"]: p for p in E.products()}
    for edit_index, e in enumerate(edits):
        a = e.get("action")
        if a == "change_delivery":
            delivery = e.get("delivery") or "tomorrow"
            changes.append(f"delivery → {E.delivery_label(delivery)}")
            continue
        m = E.match(e.get("item"), e.get("item_en"), None, phone)
        cands = set(m["candidates"] or [])
        if e.get("_target_line_id"):
            tgt = next((l for l in lines if l["id"] == e["_target_line_id"]), None)
        else:
            matches = [l for l in lines if l["sku"] in cands and not l.get("removed")]
            if len(matches) > 1:
                options = [{"line_id": l["id"], "name": l["name"], "display": l["display"]}
                           for l in matches]
                question = "Order mein yeh item ek se zyada hai. Kis wali mein tabdeeli karni hai? Number reply karein:\n"
                question += "\n".join(f"{i}. {item['name']} — {item['display']}"
                                      for i, item in enumerate(options, 1))
                state = get_state(phone) or {}
                state["order_id"] = oid
                return ask(phone, state, {
                    "type": "edit_target",
                    "question": question,
                    "options": options,
                    "edits": copy.deepcopy(edits),
                    "edit_index": edit_index,
                    "order_version": o["version"],
                    "owner_approved": owner_approved,
                }, mid)
            tgt = matches[0] if matches else None
        if a == "set_quantity" and (E.parse_quantity(e.get("quantity_raw"), e.get("quantity")) or 0) <= 0 and tgt:
            a = "remove"
        if a == "remove":
            if not tgt:
                problems.append(f"'{e.get('item')}' order mein nahi mila"); continue
            tgt.update(removed=True, changed=True, prev={"display": tgt["display"], "amount": tgt["amount"]})
            changes.append(f"removed {tgt['name']}")
        elif a in ("set_quantity", "add"):
            qty, unit = raw_to_qty_unit(e)
            if tgt:
                p = prods[tgt["sku"]]
                conv = E.to_catalog_unit(p, qty, unit or (tgt["unit"] if tgt.get("sell_as") != "piece" else "piece"))
                if not conv:
                    problems.append(f"'{e.get('item')}' ki quantity/unit samajh nahi aayi"); continue
                if a == "add":
                    conv = (conv[0] + tgt["qty"], conv[1], (conv[2] or 0) + (tgt.get("pieces") or 0) if conv[1] == "piece" else None)
                avail = p["stock"] + tgt["qty"]
                if conv[0] > avail:
                    problems.append(f"{p['name']} sirf {E.fmt_qty(avail)} {p['unit']} available"); continue
                prev = {"display": tgt["display"], "amount": tgt["amount"]}
                tgt.update(qty=round(conv[0], 4), sell_as=conv[1], pieces=conv[2], changed=True, prev=prev)
                E.reprice(tgt, p)
                changes.append(f"{p['name']}: {prev['display']} → {tgt['display']}")
            elif a == "add" and m["status"] == "ok":
                p = prods[m["sku"]]
                conv = E.to_catalog_unit(p, qty, unit)
                if not conv or conv[0] > p["stock"]:
                    problems.append(f"{p['name']} add nahi ho saka (unit/stock)"); continue
                nl = E.make_line(p, conv[0], conv[1], conv[2], raw_item=e.get("item"), changed=True)
                lines.append(nl)
                changes.append(f"added {nl['display']} {p['name']}")
            else:
                problems.append(f"'{e.get('item')}' order mein nahi mila")
    if not changes:
        return [say(phone, "Koi tabdeeli nahi hui: " + "; ".join(problems or ["edit samajh nahi aaya"]), oid)]
    total = E.order_total(lines)
    ver = o["version"] + 1
    diff = round(total - float(o["total"]), 2)
    credit_review = None
    stale = False
    packed_status = None
    with db.conn() as c:
        locked = c.execute("SELECT version,status FROM orders WHERE id=%s FOR UPDATE", (oid,)).fetchone()
        if not locked or locked["version"] != o["version"]:
            stale = True
        elif locked["status"] not in ("new", "packed", "delivered"):
            stale = True
        elif locked["status"] in ("packed", "delivered") and not owner_approved:
            packed_status = locked["status"]
        else:
            if o["payment"] == "credit" and diff > 0 and not owner_approved:
                credit = c.execute("SELECT credit_limit,balance FROM customers WHERE phone=%s FOR UPDATE",
                                   (phone,)).fetchone()
                limit = float(credit["credit_limit"] or 0) if credit else 0
                balance = float(credit["balance"] or 0) if credit else 0
                new_balance = round(balance + diff, 2)
                if new_balance > limit:
                    credit_review = {"balance": balance, "limit": limit, "new_balance": new_balance}
            if not credit_review:
                E.stock_delta(c, oid, old_lines, lines, f"order #{oid} edit v{ver}")
                if abs(diff) > 0.001:
                    E.ledger_entry(c, phone, oid, "adjustment", o["payment"], diff, f"v{ver} edit")
                c.execute("""UPDATE orders SET lines=%s, total=%s, version=%s, delivery=%s, updated_at=now() WHERE id=%s""",
                          (db.J(lines), total, ver, delivery, oid))
                c.execute("""INSERT INTO order_versions (order_id, version, lines, total, delivery, changes)
                             VALUES (%s,%s,%s,%s,%s,%s)""",
                          (oid, ver, db.J(lines), total, delivery, db.J(changes)))
    if stale:
        return [say(phone, "Order update ho chuka hai. Apni tabdeeli dobara bhej dein.", oid)]
    if packed_status:
        return request_packed_edit(phone, {**o, "status": packed_status}, edits, mid)
    if credit_review:
        decision("credit_limit", phone, oid,
                 f"{phone}: edit adds {rs(diff)}; balance {rs(credit_review['balance'])} would become "
                 f"{rs(credit_review['new_balance'])}, over the {rs(credit_review['limit'])} credit limit.",
                 {"operation": "edit", "edits": edits, "version": o["version"]})
        set_state(phone, {"order_id": oid, "pending": {
            "type": "awaiting_owner", "question": "Your order edit is awaiting owner approval."
        }})
        return [say(phone, "Is tabdeeli se aap ki khata limit paar ho jayegi. Owner se approval ke liye bhej diya hai. "
                           "Approval tak bill aur stock pehle jaise rahenge.", oid)]
    if mid:
        trace(mid, phone, "edit applied (affected lines only)", {"order_id": oid, "version": ver, "changes": changes,
                                                                  "problems": problems, "new_total": total})
    out = [say(phone, whatsapp_text(oid), oid)]
    whatsapp.queue_receipt(oid)  # highlighted v2 receipt
    if problems:
        out.append(say(phone, "Note: " + "; ".join(problems), oid))
    return out

# ================================================================ owner actions

def owner_resolve(did, action, note=None):
    d = db.one("SELECT * FROM decisions WHERE id=%s", (did,))
    if not d or d["status"] != "open":
        return {"ok": False, "error": "not open"}
    phone, oid, kind = d["phone"], d["order_id"], d["kind"]
    payload = d.get("payload") or {}
    msgs = []
    if kind in ("new_credit", "credit_limit"):
        if kind == "credit_limit" and payload.get("operation") == "edit":
            current = get_order(oid)
            if action == "approve" and current and current["version"] == payload.get("version"):
                set_state(phone, {})
                msgs = apply_edits(oid, payload["edits"], owner_approved=True,
                                   expected_version=payload["version"])
            elif action == "approve":
                set_state(phone, {})
                msgs = [say(phone, "Order update ho chuka hai. Tabdeeli dobara bhej dein.", oid)]
            else:
                set_state(phone, {})
                msgs = [say(phone, "Owner ne tabdeeli approve nahi ki. Aap ka pehle wala order bilkul unchanged hai.", oid)]
        elif oid:
            st = get_state(phone)
            st["order_id"] = oid
            if action == "approve":
                msgs = confirm(phone, customer(phone), st, None, owner_approved=True)
            else:
                db.run("UPDATE orders SET status='cancelled' WHERE id=%s", (oid,))
                set_state(phone, {})
                msgs = [say(phone, "Maazrat, owner ne yeh udhaar order approve nahi kiya. Cash par order karna ho to bata dein.", oid)]
        else:
            msgs = [say(phone, "Owner ne aap ki udhaar request approve kar di hai. Ab apni list bhej dein." if action == "approve"
                    else "Maazrat, owner ne yeh udhaar request approve nahi ki.")]
            if action == "approve":
                db.run("UPDATE customers SET credit_limit=GREATEST(credit_limit,%s) WHERE phone=%s",
                       (payload.get("amount", 0), phone))
    elif kind == "packed_edit":
        current = get_order(oid)
        if action == "approve" and payload.get("version") is not None \
                and (not current or current["version"] != payload["version"]):
            msgs = [say(phone, "Order update ho chuka hai. Tabdeeli dobara bhej dein.", oid)]
        elif action == "approve" and any(e.get("action") == "cancel_order" for e in payload["edits"]):
            msgs = cancel_confirmed(oid)
        elif action == "approve":
            msgs = apply_edits(oid, payload["edits"], owner_approved=True,
                               expected_version=payload.get("version"))
        else:
            msgs = [say(phone, f"Order #{oid} pack ho chuka hai, is liye tabdeeli mumkin nahi. Maazrat.", oid)]
    elif kind in ("complaint", "question", "price_dispute"):
        if note:
            msgs = [say(phone, f"Owner: {note}")]
    elif kind == "duplicate" and action == "approve" and note:
        msgs = [say(phone, note)]
    db.run("UPDATE decisions SET status=%s, resolution=%s, resolved_at=now() WHERE id=%s",
           ("approved" if action == "approve" else "rejected", note, did))
    return {"ok": True, "messages": msgs}


def owner_correct_line(oid, line_id, sku):
    """Owner corrects a matched item -> fix the line (code reprices/stock) and persist learning."""
    o = get_order(oid)
    lines = o["lines"]
    l = find_line(lines, line_id)
    p = E.product(sku)
    if not l or not p:
        return {"ok": False}
    old = copy.deepcopy(lines)
    phrase = (l.get("raw_item") or l["name"]).lower()
    l.update(sku=sku, name=p["name"], unit=p["unit"])
    if l.get("sell_as") == "piece" and not p.get("piece_price"):
        l["sell_as"], l["pieces"] = "unit", None
    E.reprice(l, p)
    total = E.order_total(lines)
    with db.conn() as c:
        if o["stock_applied"]:
            E.stock_delta(c, oid, old, lines, f"owner correction #{oid}")
            diff = round(total - float(o["total"]), 2)
            if abs(diff) > 0.001:
                E.ledger_entry(c, o["phone"], oid, "adjustment", o["payment"], diff, "owner correction")
        c.execute("UPDATE orders SET lines=%s, total=%s, updated_at=now() WHERE id=%s", (db.J(lines), total, oid))
        c.execute("INSERT INTO corrections (phrase, phone, sku) VALUES (%s,%s,%s),(%s,NULL,%s)",
                  (phrase, o["phone"], sku, phrase, sku))
    return {"ok": True, "learned": {"phrase": phrase, "sku": sku}}
