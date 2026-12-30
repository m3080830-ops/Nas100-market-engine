import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import nas100_variant_b_engine as engine

PORT = int(os.environ.get("PORT", "3000"))


def esc(value):
    text = str(value if value is not None else "—")
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _fetch_rows(query, params=()):
    conn = engine.db()
    try:
        return [dict(row) for row in conn.execute(query, params)]
    finally:
        conn.close()


def page():
    snap = engine.snapshot()
    db_error = None
    try:
        trades = _fetch_rows("SELECT * FROM trades ORDER BY id DESC LIMIT 200")
        events = _fetch_rows("SELECT * FROM events ORDER BY id DESC LIMIT 100")
    except Exception as exc:
        trades = []
        events = []
        db_error = str(exc)

    cards = ""
    for sym, s in snap.items():
        rg = s["range"] or {}
        pos = s["position"] or {}
        o = s["oco"] or {}
        cards += (
            f"<section class=card>"
            f"<h2>{esc(sym)}</h2>"
            f"<p class=muted>DATA: {esc(s['health'])} · M1: {esc(s['last_m1'])}</p>"
            f"<div class=price>{esc(s['price'])}</div>"
            f"<p>Range: {esc(rg.get('status'))} · High {esc(rg.get('high'))} · Mid {esc(rg.get('mid'))} · Low {esc(rg.get('low'))}</p>"
            f"<p>OCO paper: Buy-stop {esc(o.get('buy_stop'))} · Sell-stop {esc(o.get('sell_stop'))}</p>"
            f"<p>Position: {esc(pos.get('direction'))} · Entry {esc(pos.get('entry'))} · SL {esc(pos.get('sl'))}</p>"
            f"<p class=error>{esc(s['last_error'])}</p>"
            f"</section>"
        )

    rows = "".join(
        f"<tr>"
        f"<td>{esc(t['closed_at'])}</td>"
        f"<td>{esc(t['symbol'])}</td>"
        f"<td>{esc(t['direction'])}</td>"
        f"<td>{esc(t['entry'])}</td>"
        f"<td>{esc(t['exit'])}</td>"
        f"<td>{esc(t['exit_reason'])}</td>"
        f"<td>{esc(round(t['pnl_points'], 4))}</td>"
        f"<td>{esc(round(t['r_multiple'], 3) if t['r_multiple'] is not None else '—')}</td>"
        f"</tr>"
        for t in trades
    )

    ev = "".join(
        f"<tr>"
        f"<td>{esc(e['ts'])}</td>"
        f"<td>{esc(e['symbol'])}</td>"
        f"<td>{esc(e['event'])}</td>"
        f"<td>{esc(e['price'])}</td>"
        f"</tr>"
        for e in events
    )

    db_notice = f"<section class=card><p class=error>DB error: {esc(db_error)}</p></section>" if db_error else ""

    return (
        f"<!doctype html><html><head><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<meta http-equiv=refresh content=10>"
        f"<title>Eptune Engine — Variant B</title>"
        f"<style>"
        f"body{{margin:0;background:#0b0e13;color:#edf1f7;font:14px Arial;padding:20px}}"
        f"h1{{margin:0}}.muted{{color:#99a5b5}}"
        f".card{{background:#171d27;border:1px solid #303a49;border-radius:12px;padding:18px;margin:16px 0}}"
        f".price{{font-size:30px;font-weight:bold}}.error{{color:#ff8585}}"
        f"table{{border-collapse:collapse;width:100%;font-size:12px}}"
        f"td,th{{padding:8px;border-bottom:1px solid #303a49;text-align:left}}"
        f".wrap{{overflow-x:auto}}"
        f"</style></head><body>"
        f"<h1>Eptune Engine — NAS100 · Variant B</h1>"
        f"<p class=muted>Paper simulation · MEXC public market data · No real orders</p>"
        f"{db_notice}{cards}"
        f"<section class=card><h2>Closed paper positions</h2><div class=wrap><table>"
        f"<tr><th>Closed UTC</th><th>Symbol</th><th>Side</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Points</th><th>R</th></tr>"
        f"{rows}</table></div></section>"
        f"<section class=card><h2>Event log</h2><div class=wrap><table>"
        f"<tr><th>UTC</th><th>Symbol</th><th>Event</th><th>Price</th></tr>"
        f"{ev}</table></div></section>"
        f"</body></html>"
    )


class Handler(BaseHTTPRequestHandler):
    def _send_bytes(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            snap = engine.snapshot()
            healthy = bool(snap) and all(v.get("health") == "OK" for v in snap.values())
            body = json.dumps({"status": "ok" if healthy else "degraded", "symbols": snap}).encode()
            self._send_bytes(200 if healthy else 503, "application/json", body)
            return
        if self.path == "/api/state":
            body = json.dumps(engine.snapshot()).encode()
            self._send_bytes(200, "application/json", body)
            return
        body = page().encode()
        self._send_bytes(200, "text/html; charset=utf-8", body)
        return

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    engine.init_db()
    threading.Thread(target=engine.run, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
