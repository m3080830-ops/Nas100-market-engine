import json, os, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import oco_engine as engine

PORT=int(os.environ.get("PORT","3000"))
def page():
    snap=engine.snapshot()
    conn = engine.db()
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        trades=[dict(x) for x in conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 200")]
        events=[dict(x) for x in conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100")]
    except Exception as exc:
        trades=[]; events=[]
        db_error=f"Database temporarily unavailable: {exc}"
    else:
        db_error=None
    finally:
        conn.close()
    esc=lambda x: (str(x if x is not None else "—").replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;").replace("'","&#39;"))
    cards=""
    for sym,s in snap.items():
        rg=s["range"] or {}; pos=s["position"] or {}; o=s["oco"] or {}
        cards+=f"""<section class=card><h2>{esc(sym)}</h2><p class=muted>DATA: {esc(s['health'])} · M1: {esc(s['last_m1'])}</p>
        <div class=price>{esc(s['price'])}</div><p>Range: {esc(rg.get('status'))} · High {esc(rg.get('high'))} · Mid {esc(rg.get('mid'))} · Low {esc(rg.get('low'))}</p>
        <p>OCO paper: Buy-stop {esc(o.get('buy_stop'))} · Sell-stop {esc(o.get('sell_stop'))}</p>
        <p>Position: {esc(pos.get('direction'))} · Entry {esc(pos.get('entry'))} · SL {esc(pos.get('sl'))}</p>
        <p class=error>{esc(s['last_error'])}</p></section>"""
    rows="".join(f"<tr><td>{esc(t['closed_at'])}</td><td>{esc(t['symbol'])}</td><td>{esc(t['direction'])}</td><td>{esc(t['entry'])}</td><td>{esc(t['exit'])}</td><td>{esc(t['exit_reason'])}</td><td>{esc(round(t['pnl_points'],4))}</td><td>{esc(round(t['r_multiple'],3) if t['r_multiple'] is not None else '—')}</td></tr>" for t in trades)
    ev="".join(f"<tr><td>{esc(e['ts'])}</td><td>{esc(e['symbol'])}</td><td>{esc(e['event'])}</td><td>{esc(e['price'])}</td></tr>" for e in events)
    return f"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><meta http-equiv=refresh content=10><title>OCO Variant A</title>
    <style>body{{margin:0;background:#0b0e13;color:#edf1f7;font:14px Arial;padding:20px}}h1{{margin:0}}.muted{{color:#99a5b5}}.card{{background:#171d27;border:1px solid #303a49;border-radius:12px;padding:18px;margin:16px 0}}.price{{font-size:30px;font-weight:bold}}.error{{color:#ff8585}}table{{border-collapse:collapse;width:100%;font-size:12px;overflow:auto}}td,th{{padding:8px;border-bottom:1px solid #303a49;text-align:left}}.wrap{{overflow-x:auto}}</style></head><body>
    <h1>Neptune Engine — NAS100 · Variant A</h1><p class=muted>Paper simulation · MEXC public market data · No real orders</p>{cards}<p class=error>{esc(db_error)}</p>
    <section class=card><h2>Closed paper positions</h2><div class=wrap><table><tr><th>Closed UTC</th><th>Symbol</th><th>Side</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Points</th><th>R</th></tr>{rows}</table></div></section>
    <section class=card><h2>Event log</h2><div class=wrap><table><tr><th>UTC</th><th>Symbol</th><th>Event</th><th>Price</th></tr>{ev}</table></div></section></body></html>"""
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path=="/health":
            snap=engine.snapshot()
            healthy=bool(snap) and all(v.get("health")=="OK" for v in snap.values())
            body=json.dumps({"status":"ok" if healthy else "degraded","symbols":snap}).encode()
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path=="/api/state":
            try:
                body=json.dumps(engine.snapshot()).encode()
                status=200
            except Exception as exc:
                body=json.dumps({"error":"state temporarily unavailable","detail":str(exc)}).encode()
                status=503
            self.send_response(status)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        body=page().encode()
        self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self,*args): pass
if __name__=="__main__":
    engine.init_db()
    threading.Thread(target=engine.run,daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0",PORT),Handler).serve_forever()
