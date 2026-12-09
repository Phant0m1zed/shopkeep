"""QR invoice verification: every invoice version gets a unique random token printed as a QR code.
Scanning it opens /verify/<token>, which shows whether the invoice is genuine, the order status and whether a
newer version of the invoice exists."""
import os
import secrets
import socket

from . import db, engine as E


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))  # no packet is sent; picks the LAN interface
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def base_url():
    """PUBLIC_BASE_URL (e.g. an ngrok/cloudflared URL) or this laptop's LAN address, so a phone on the same Wi-Fi can open it."""
    env = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return env or f"http://{lan_ip()}:{os.environ.get('PORT', 5000)}"


def token_for(order_id, version):
    row = db.one("SELECT token FROM invoice_qr WHERE order_id=%s AND version=%s", (order_id, version))
    if row:
        return row["token"]
    tok = secrets.token_urlsafe(9)
    db.run("""INSERT INTO invoice_qr (token, order_id, version) VALUES (%s,%s,%s)
              ON CONFLICT (order_id, version) DO NOTHING""", (tok, order_id, version))
    return db.one("SELECT token FROM invoice_qr WHERE order_id=%s AND version=%s", (order_id, version))["token"]


def url_for(order_id, version):
    return f"{base_url()}/verify/{token_for(order_id, version)}"


def mask(phone):
    d = phone or ""
    return d[:-7] + "•••" + d[-4:] if len(d) > 8 else d


def resolve(token, count_scan=True):
    row = db.one("SELECT * FROM invoice_qr WHERE token=%s", (token,))
    if not row:
        return {"valid": False, "token": token}
    if count_scan:
        db.run("UPDATE invoice_qr SET scans=scans+1, last_scan=now() WHERE token=%s", (token,))
    o = db.one("SELECT o.*, c.name AS customer FROM orders o LEFT JOIN customers c ON c.phone=o.phone WHERE o.id=%s",
               (row["order_id"],))
    vers = db.q("SELECT * FROM order_versions WHERE order_id=%s ORDER BY version", (row["order_id"],))
    if not o or not vers:
        return {"valid": False, "token": token}
    this = next((v for v in vers if v["version"] == row["version"]), vers[-1])
    latest = vers[-1]
    newer = [v for v in vers if v["version"] > this["version"]]
    latest_tok = token_for(o["id"], latest["version"])
    return {
        "valid": True, "token": token, "order_id": o["id"], "customer": o["customer"] or "Customer",
        "phone": mask(o["phone"]), "status": o["status"], "payment": o["payment"],
        "delivery": E.delivery_label(o["delivery"]),
        "version": this["version"], "issued_at": str(this["created_at"])[:16], "total": float(this["total"]),
        "lines": [{"name": l["name"], "display": l.get("display", ""), "amount": 0 if l.get("removed") else l["amount"],
                   "removed": bool(l.get("removed")), "changed": bool(l.get("changed"))} for l in this["lines"]],
        "latest_version": latest["version"], "is_latest": not newer and o["status"] != "cancelled",
        "latest_total": float(latest["total"]), "latest_issued_at": str(latest["created_at"])[:16],
        "changes_since": [c for v in newer for c in (v["changes"] or [f"v{v['version']} issued"])],
        "cancelled": o["status"] == "cancelled",
        "pdf_this": f"/invoice/{o['id']}.pdf?v={this['version']}",
        "pdf_latest": f"/invoice/{o['id']}.pdf?v={latest['version']}",
        "verify_latest": f"/verify/{latest_tok}",
        "scans": (row["scans"] or 0) + (1 if count_scan else 0),
    }
