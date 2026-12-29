"""Single-user, loopback-only local review dashboard. No JS/CDNs or networking out."""
from __future__ import annotations
from html import escape
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
import secrets
from .core import connect,snapshot,candidates,decide,export_files,money,InputError

CSS="""*{box-sizing:border-box} :root{color-scheme:light;--ink:#12343a;--muted:#526d70;--accent:#067b70;--line:#d7e5e2;--paper:#fff;--bg:#f1f7f4} body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif} header{padding:24px max(24px,calc((100% - 1240px)/2));background:#113b3b;color:white} header h1{margin:0;font-size:30px;letter-spacing:-1px} header p{margin:4px 0 14px;color:#cce5dc} nav{display:flex;flex-wrap:wrap;gap:12px} nav a{color:#fff;border:1px solid #65938b;border-radius:8px;padding:8px 14px;text-decoration:none} nav a:focus,button:focus,a:focus,textarea:focus,input:focus{outline:3px solid #d19c39;outline-offset:3px} main{max-width:1240px;margin:0 auto;padding:24px} h2{margin:22px 0 8px;font-size:23px} .tag{display:inline-block;border-radius:999px;background:#dcefe7;color:#154c42;padding:3px 10px;font-size:13px;font-weight:600} .tag.review,.tag.duplicate{background:#ffedc5;color:#744708}.tag.excluded{background:#e0e5e5;color:#465354} .card{background:white;border:1px solid var(--line);border-radius:15px;padding:20px;margin:14px 0;box-shadow:0 3px 10px #103a3310} .metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:14px;margin:12px 0} .metric{background:#f7faf9;border:1px solid var(--line);border-radius:12px;padding:14px} .metric small{color:var(--muted);font-size:13px}.metric strong{display:block;font-size:24px;margin-top:7px;overflow-wrap:anywhere} .bar{height:8px;border-radius:9px;background:#dce6e5;overflow:hidden}.bar i{display:block;background:#08766a;height:8px} .tablewrap{overflow:auto} table{width:100%;border-collapse:collapse;text-align:left;font-size:14px} th,td{padding:12px 10px;border-bottom:1px solid var(--line);vertical-align:top} th{color:var(--muted);font-weight:650;background:#f7faf9} tbody tr:hover{background:#f9fcfb} a{color:#076d65;font-weight:650} small,.muted{color:var(--muted)} form{margin:12px 0} textarea{font:inherit;padding:10px;border:1px solid #759894;border-radius:8px;width:100%;max-width:640px;display:block;margin:8px 0} button,.button{background:#08786d;border:0;border-radius:8px;font:inherit;font-weight:650;color:white;padding:10px 16px;cursor:pointer;text-decoration:none;display:inline-block} .danger{background:#85520c} .error{background:#ffefcf;color:#714400;padding:14px;border-radius:8px} .subtle{padding:10px 0;color:#526d70} footer{margin:28px 0;color:#526d70;font-size:13px} @media(max-width:640px){header{padding:18px}main{padding:14px}.card{padding:12px}h2{font-size:20px}}"""
def e(x):return escape(str(x),quote=True)
def badge(s):return f'<span class="tag {e(s)}">{e(s.upper())}</span>'
def table(headers,rows):
    return '<div class="tablewrap"><table><thead><tr>'+''.join(f'<th scope="col">{e(h)}</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{c}</td>' for c in row)+'</tr>' for row in rows)+'</tbody></table></div>'
def page(title,body):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} · VendorClose</title><style>{CSS}</style></head><body><header><h1>VendorClose<span style="color:#9bddd0">.</span></h1><p>Invoice-to-payment reconciliation · local workspace</p><nav aria-label="Navigation"><a href="/">Overview</a><a href="/review">Review queue</a><a href="/invoices">Invoices</a><a href="/payments">Payments</a><a href="/audit">Audit trail</a><a href="/exports">Exports</a></nav></header><main>{body}<footer>Single-user local tool. No bank access, payments, cloud storage, or external integrations. Review against original records before accounting use.</footer></main></body></html>"""
def overview(s):
    h='<h2>Close the books with confidence.</h2><p class="muted">Exact references can be applied automatically. Unclear payments stay in review until you decide.</p>'
    if not s["batch"]:return h+'<div class="card">No batch imported. Run <code>python -m vendorclose --db vendorclose.sqlite3 import invoices.csv payments.csv</code> then refresh this page.</div>'
    for c,r in s["summary"].items():
        ratio=100*r["allocated"]/r["invoice_total"] if r["invoice_total"] else 0
        h+=f'<section class="card"><h2>{e(c)} reconciliation <span class="tag">{r["invoice_rows"]} invoice rows</span></h2><div class="metrics">'
        for label,value in (("Eligible invoices",money(r["invoice_total"])),("Allocated net",money(r["allocated"])),("Outstanding",money(r["outstanding"])),("Needs review",r["review_count"])):
            h+=f'<div class="metric"><small>{e(label)}</small><strong>{e(value)}</strong></div>'
        h+=f'</div><div class="bar" aria-label="{ratio:.1f}% allocated"><i style="width:{ratio:.2f}%"></i></div><p class="subtle">{ratio:.1f}% allocated · {r["auto_count"]} auto · {r["manual_count"]} manual · {r["excluded_count"]} excluded · {r["invoice_duplicate_rows"]} duplicate invoice rows quarantined ({e(money(r["quarantined_invoice"]))})</p><a class="button" href="/review">Open review queue</a></section>'
    return h
def payment_table(rows):
    return table(("Payment","Supplier","Date","Amount","Reference","Status","Reason / action"),[
        [e(f"#{r['id']} · {r['payment_ref']}"),e(r["vendor"]),e(r["paid_on"]),e(r["currency"]+" "+money(r["amount"])),e(r["invoice_ref"] or "—"),badge(r["status"]),f'{e(r["reason"])} <br><a href="/payment?id={r["id"]}">{"Review" if r["status"]=="review" else "Details"}</a>']
        for r in rows])
def payment_detail(conn,pid,token):
    s=snapshot(conn);p=next((r for r in s["payments"] if r["id"]==pid),None)
    if not p:raise InputError("unknown payment row")
    h=f'<a href="/review">← Review queue</a><h2>Payment #{pid} · {e(p["payment_ref"])}</h2><div class="card"><p>{badge(p["status"])} <b>{e(p["vendor"])} · {e(p["currency"]+" "+money(p["amount"]))}</b></p><p>Paid {e(p["paid_on"])} · invoice reference: {e(p["invoice_ref"] or "not supplied")}</p><p>{e(p["reason"])}</p></div>'
    base=f'<input type="hidden" name="token" value="{e(token)}"><input type="hidden" name="pid" value="{pid}">'
    if p["status"]=="review":
        cs=candidates(conn,pid);h+='<h2>Candidate invoices</h2><p class="muted">Same supplier and currency only. A plausible candidate is not proof; check the original remittance.</p>'
        if not cs:h+='<p>No same-supplier/currency candidates. Correct the source or exclude only after checking.</p>'
        for i in cs:
            h+=f'<div class="card"><b>#{i["id"]} · {e(i["invoice_ref"])}</b> <span class="tag">{e(i["currency"]+" "+money(i["remaining"]))} outstanding</span><p>{e(i["reason"])}</p>'
            if i["eligible"]:
                h+=f'<form method="post" action="/decision">{base}<input type="hidden" name="action" value="match"><input type="hidden" name="iid" value="{i["id"]}"><label for="note{i["id"]}">Evidence / review note</label><textarea id="note{i["id"]}" name="note" required maxlength="180" rows="2"></textarea><button>Confirm match</button></form>'
            h+='</div>'
        h+=f'<section class="card"><h2>Exclude without matching</h2><p>Use for investigated duplicate, non-invoice cash flow, or other documented exceptions. Excluded amounts remain in reports.</p><form method="post" action="/decision">{base}<input type="hidden" name="action" value="exclude"><label for="exclude">Reason</label><textarea name="note" id="exclude" required maxlength="180" rows="2"></textarea><button class="danger">Exclude payment</button></form></section>'
    else:
        h+=f'<div class="card"><h2>Reopen decision</h2><p>Retains previous audit entries. The item stays in manual review.</p><form method="post" action="/decision">{base}<input type="hidden" name="action" value="reopen"><label for="reopen">Reason</label><textarea id="reopen" name="note" required maxlength="180" rows="2"></textarea><button class="danger">Reopen payment</button></form></div>'
    return h

def handler(db,token):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def valid_host(self):return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}",f"localhost:{self.server.server_port}"}
        def respond(self,code,body,ctype="text/html; charset=utf-8",extra=None):
            if isinstance(body,str):body=body.encode()
            self.send_response(code);self.send_header("Content-Type",ctype);self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff");self.send_header("X-Frame-Options","DENY");self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            for k,v in (extra or {}).items():self.send_header(k,v)
            self.end_headers();self.wfile.write(body)
        def do_GET(self):
            if not self.valid_host():return self.respond(403,"Forbidden")
            path=urlsplit(self.path);conn=connect(db)
            try:
                if path.path.startswith("/download/"):
                    name=path.path.removeprefix("/download/");files=export_files(conn)
                    if name not in files:return self.respond(404,"Not found")
                    return self.respond(200,files[name],"application/json" if name.endswith(".json") else "text/csv; charset=utf-8",{"Content-Disposition":f'attachment; filename="{name}"'})
                s=snapshot(conn)
                if path.path=="/":body=overview(s)
                elif path.path=="/review":body='<h2>Review queue</h2><p class="muted">No ambiguous payment is matched on amount alone.</p><div class="card">'+payment_table([r for r in s["payments"] if r["status"]=="review"])+'</div>'
                elif path.path=="/payments":body='<h2>All payment records</h2><div class="card">'+payment_table(s["payments"])+'</div>'
                elif path.path=="/invoices":
                    body='<h2>Invoice balances</h2><p class="muted">Duplicates are quarantined from eligible totals.</p><div class="card">'+table(("Invoice","Supplier","Currency","Gross","Allocated","Outstanding","Status"),[[e(f"#{r['id']} · {r['invoice_ref']}"),e(r["vendor"]),e(r["currency"]),e(money(r["amount"])),e(money(r["allocated"])),e(money(r["remaining"])),badge(r["status"])] for r in s["invoices"]])+'</div>'
                elif path.path=="/audit":
                    body='<h2>Decision history</h2><div class="card">'+table(("Time (SQLite UTC)","Event","Payment row","Invoice row","Details"),[[e(r[k] if r[k] is not None else "—") for k in ("at","event","payment_id","invoice_id","note")] for r in reversed(s["audit"])])+'</div>'
                elif path.path=="/payment":body=payment_detail(conn,int(parse_qs(path.query)["id"][0]),token)
                elif path.path=="/exports":
                    body='<h2>Export reconciliation evidence</h2><div class="card"><p>CSV text cells starting with spreadsheet formula prefixes are escaped. Summary JSON contains integer cents.</p>'+''.join(f'<p><a href="/download/{name}">{e(name)} ↓</a></p>' for name in export_files(conn))+'</div>'
                else:return self.respond(404,page("Not found","<h2>Not found</h2>"))
                self.respond(200,page("Workspace",body))
            except (InputError,ValueError,KeyError):self.respond(400,page("Error","<p class='error'>Unknown or invalid record.</p>"))
            finally:conn.close()
        def do_POST(self):
            if not self.valid_host():return self.respond(403,"Forbidden")
            if self.path!="/decision":return self.respond(404,"Not found")
            origin=self.headers.get("Origin")
            if origin and origin!=f"http://{self.headers.get('Host')}":return self.respond(403,"Forbidden")
            if not self.headers.get("Content-Type","").startswith("application/x-www-form-urlencoded"):return self.respond(415,"Unsupported content type")
            try:
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=8192:return self.respond(413,"Invalid body size")
                data=parse_qs(self.rfile.read(length).decode("utf-8"),keep_blank_values=True,max_num_fields=8)
                if any(len(v)!=1 for v in data.values()):raise InputError("duplicate form field")
                if not secrets.compare_digest(data.get("token",[""])[0],token):return self.respond(403,"Forbidden")
                pid=int(data["pid"][0]);action=data["action"][0];iid=int(data["iid"][0]) if "iid" in data else None
                conn=connect(db)
                try:decide(conn,pid,action,iid,data["note"][0])
                finally:conn.close()
                self.respond(303,b"",extra={"Location":f"/payment?id={pid}"})
            except (InputError,KeyError,ValueError,UnicodeError) as exc:self.respond(400,page("Decision rejected",f'<p class="error">{e(exc)}</p><a href="/review">Back to review</a>'))
    return Handler

def serve(db,port=8765):
    conn=connect(db);conn.close()
    if not 1<=port<=65535:raise InputError("port must be 1–65535")
    server=ThreadingHTTPServer(("127.0.0.1",port),handler(db,secrets.token_urlsafe(32)))
    print(f"VendorClose is local only: http://127.0.0.1:{server.server_port}",flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
