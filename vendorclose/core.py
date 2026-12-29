"""Deterministic single-batch reconciliation and durable local review."""
from __future__ import annotations
import csv
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

INV_FIELDS = ("vendor", "invoice_id", "issued", "currency", "amount")
PAY_FIELDS = ("payment_id", "vendor", "date", "currency", "amount", "invoice_ref")
MAX_BYTES = 8_000_000
MAX_ROWS = 20_000
MAX_CENTS = 10**13
class InputError(ValueError): pass

def normalize(s): return unicodedata.normalize("NFKC", s).strip().casefold()
def money(cents): return f"{Decimal(cents)/100:.2f}"
def clean(s, field, optional=False):
    if s is None or not isinstance(s, str): raise InputError(f"{field}: missing")
    s=s.strip()
    if not optional and not s: raise InputError(f"{field}: required")
    if len(s)>180 or any(ord(x)<32 or ord(x)==127 for x in s): raise InputError(f"{field}: max 180 characters; no control characters")
    return s
def cents(value, positive=False):
    if not re.fullmatch(r"-?\d{1,11}(?:\.\d{1,2})?",value): raise InputError("amount: plain decimal with at most two decimal places")
    try: result=int(Decimal(value)*100)
    except InvalidOperation as exc: raise InputError("invalid amount") from exc
    if result == 0 or (positive and result<0) or abs(result)>MAX_CENTS: raise InputError("amount: nonzero and within supported range; invoices must be positive")
    return result
def iso(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",value): raise InputError("date: YYYY-MM-DD required")
    try: return date.fromisoformat(value).isoformat()
    except ValueError as exc: raise InputError("invalid calendar date") from exc
def currency(value):
    if not re.fullmatch(r"[A-Za-z]{3}",value): raise InputError("currency: three ASCII letters")
    return value.upper()
def csv_rows(raw, fields):
    if len(raw)>MAX_BYTES: raise InputError("CSV exceeds 8 MB")
    try: data=raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc: raise InputError("CSV must be UTF-8") from exc
    try:
        reader=csv.DictReader(io.StringIO(data,newline=""),strict=True)
        if reader.fieldnames is None or len(reader.fieldnames)!=len(fields) or set(reader.fieldnames)!=set(fields): raise InputError("required headers: "+", ".join(fields))
        result=[]
        for i,row in enumerate(reader,2):
            if len(result)>=MAX_ROWS: raise InputError("CSV exceeds 20,000 records")
            if None in row or any(v is None for v in row.values()): raise InputError(f"row {i}: wrong number of columns")
            try: result.append((i,{k:clean(v,k,k=="invoice_ref") for k,v in row.items()}))
            except InputError as exc: raise InputError(f"row {i}: {exc}") from exc
        if not result: raise InputError("CSV has no data records")
        return result
    except csv.Error as exc: raise InputError(f"invalid CSV: {exc}") from exc
def parse(raw,invoice):
    fields=INV_FIELDS if invoice else PAY_FIELDS
    parsed=[]
    for i,r in csv_rows(raw,fields):
        try:
            vendor=r["vendor"]; c=currency(r["currency"]); amount=cents(r["amount"],invoice)
            if invoice:
                ident=r["invoice_id"];parsed.append((i,vendor,normalize(vendor),ident,normalize(ident),iso(r["issued"]),c,amount))
            else:
                ident=r["payment_id"];ref=r["invoice_ref"];parsed.append((i,ident,normalize(ident),vendor,normalize(vendor),iso(r["date"]),c,amount,ref,normalize(ref)))
        except InputError as exc: raise InputError(f"{'invoices' if invoice else 'payments'} row {i}: {exc}") from exc
    return parsed

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS batch (id INTEGER PRIMARY KEY CHECK(id=1), invoices_sha TEXT NOT NULL, payments_sha TEXT NOT NULL, imported TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS invoice (
 id INTEGER PRIMARY KEY, line INTEGER NOT NULL, vendor TEXT NOT NULL, vendor_key TEXT NOT NULL,
 invoice_ref TEXT NOT NULL, ref_key TEXT NOT NULL, issued TEXT NOT NULL, currency TEXT NOT NULL, amount INTEGER NOT NULL,
 duplicate INTEGER NOT NULL DEFAULT 0 CHECK(duplicate IN (0,1)));
CREATE INDEX IF NOT EXISTS invoice_lookup ON invoice(vendor_key,ref_key,currency);
CREATE TABLE IF NOT EXISTS payment (
 id INTEGER PRIMARY KEY, line INTEGER NOT NULL, payment_ref TEXT NOT NULL, payment_key TEXT NOT NULL, vendor TEXT NOT NULL, vendor_key TEXT NOT NULL,
 paid_on TEXT NOT NULL, currency TEXT NOT NULL, amount INTEGER NOT NULL, invoice_ref TEXT NOT NULL, ref_key TEXT NOT NULL,
 duplicate INTEGER NOT NULL DEFAULT 0 CHECK(duplicate IN (0,1)),
 status TEXT NOT NULL DEFAULT 'review' CHECK(status IN ('review','auto','manual','excluded')),
 reason TEXT NOT NULL DEFAULT 'not reconciled', invoice_id INTEGER REFERENCES invoice(id), held INTEGER NOT NULL DEFAULT 0 CHECK(held IN (0,1)),
 CHECK ((status IN ('auto','manual') AND invoice_id IS NOT NULL) OR (status IN ('review','excluded') AND invoice_id IS NULL)));
CREATE INDEX IF NOT EXISTS payment_lookup ON payment(invoice_id);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, event TEXT NOT NULL, payment_id INTEGER REFERENCES payment(id), invoice_id INTEGER REFERENCES invoice(id), note TEXT NOT NULL);
"""
def connect(path):
    conn=sqlite3.connect(str(path),timeout=10,isolation_level=None)
    conn.row_factory=sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn
@contextmanager
def txn(conn):
    conn.execute("BEGIN IMMEDIATE")
    try: yield
    except BaseException: conn.rollback();raise
    else: conn.commit()
def audit(conn,event,payment=None,invoice=None,note=""):
    conn.execute("INSERT INTO audit(event,payment_id,invoice_id,note) VALUES (?,?,?,?)",(event,payment,invoice,note))
def import_batch(conn,inv_raw,pay_raw):
    inv_hash,pay_hash=hashlib.sha256(inv_raw).hexdigest(),hashlib.sha256(pay_raw).hexdigest()
    inv,pay=parse(inv_raw,True),parse(pay_raw,False)
    with txn(conn):
        old=conn.execute("SELECT * FROM batch").fetchone()
        if old:
            if (old["invoices_sha"],old["payments_sha"])==(inv_hash,pay_hash): return False
            raise InputError("This database already holds a different batch. Use a new database file; existing review remains unchanged.")
        conn.execute("INSERT INTO batch(id,invoices_sha,payments_sha) VALUES (1,?,?)",(inv_hash,pay_hash))
        conn.executemany("INSERT INTO invoice(line,vendor,vendor_key,invoice_ref,ref_key,issued,currency,amount) VALUES(?,?,?,?,?,?,?,?)",inv)
        conn.executemany("INSERT INTO payment(line,payment_ref,payment_key,vendor,vendor_key,paid_on,currency,amount,invoice_ref,ref_key) VALUES(?,?,?,?,?,?,?,?,?,?)",pay)
        conn.execute("""UPDATE invoice SET duplicate=1 WHERE (vendor_key,ref_key) IN
                         (SELECT vendor_key,ref_key FROM invoice GROUP BY vendor_key,ref_key HAVING COUNT(*)>1)""")
        conn.execute("""UPDATE payment SET duplicate=1 WHERE payment_key IN
                         (SELECT payment_key FROM payment GROUP BY payment_key HAVING COUNT(*)>1)""")
        audit(conn,"import",note=f"invoice rows={len(inv)}; payment rows={len(pay)}; SHA256 invoices={inv_hash}; payments={pay_hash}")
        reconcile_locked(conn)
        return True

def balance(conn,iid):
    row=conn.execute("""SELECT i.amount,COALESCE(SUM(p.amount),0) AS net FROM invoice i
    LEFT JOIN payment p ON p.invoice_id=i.id WHERE i.id=? GROUP BY i.id""",(iid,)).fetchone()
    if not row: raise InputError("unknown invoice row")
    return row["amount"],row["net"]
def eligible(conn,p,i):
    if p["duplicate"]: return "duplicate payment ID — correct source"
    if i["duplicate"]: return "duplicate invoice ID — correct source"
    if p["vendor_key"]!=i["vendor_key"]: return "vendor mismatch"
    if p["currency"]!=i["currency"]: return "currency mismatch"
    if p["paid_on"]<i["issued"]: return "payment predates invoice"
    # A refund must follow enough matched positive cash. Re-check the entire
    # chronological ledger after inserting the candidate, not just net total.
    rows=list(conn.execute("SELECT id,paid_on,amount FROM payment WHERE invoice_id=?",(i["id"],)))
    events=[(r["paid_on"],r["id"],r["amount"]) for r in rows]+[(p["paid_on"],p["id"],p["amount"])]
    running=0
    for _,__,v in sorted(events):
        running+=v
        if running<0: return "refund exceeds prior allocated payment"
        if running>i["amount"]: return "payment exceeds available invoice balance"
    return None

def match(conn,p,i,status,note):
    err=eligible(conn,p,i)
    if err: raise InputError(err)
    conn.execute("UPDATE payment SET status=?,reason=?,invoice_id=?,held=0 WHERE id=?",(status,note,i["id"],p["id"]))
    audit(conn,"match_"+status,p["id"],i["id"],note)
def review_reason(conn,p,reason):
    if reason!=p["reason"]:
        conn.execute("UPDATE payment SET reason=? WHERE id=?",(reason,p["id"]))
        audit(conn,"review",p["id"],note=reason)
def reconcile_locked(conn):
    for p in conn.execute("SELECT * FROM payment WHERE status='review' AND held=0 ORDER BY paid_on,id").fetchall():
        if p["duplicate"]: review_reason(conn,p,"duplicate payment ID — correct source");continue
        if not p["ref_key"]: review_reason(conn,p,"no invoice reference — human review required");continue
        found=conn.execute("SELECT * FROM invoice WHERE vendor_key=? AND ref_key=?",(p["vendor_key"],p["ref_key"])).fetchall()
        if not found: review_reason(conn,p,"reference not found for vendor");continue
        if len(found)!=1 or found[0]["duplicate"]: review_reason(conn,p,"duplicate invoice ID — correct source");continue
        i=found[0];err=eligible(conn,p,i)
        if err: review_reason(conn,p,err);continue
        match(conn,p,i,"auto","exact vendor + reference + currency; validated chronological balance")
def reconcile(conn):
    with txn(conn): reconcile_locked(conn)

def candidates(conn,pid):
    p=conn.execute("SELECT * FROM payment WHERE id=?",(pid,)).fetchone()
    if not p: raise InputError("unknown payment row")
    if p["status"]!="review": return []
    rows=[]
    for i in conn.execute("SELECT * FROM invoice WHERE vendor_key=? AND currency=? ORDER BY issued,id",(p["vendor_key"],p["currency"])):
        gross,net=balance(conn,i["id"]);err=eligible(conn,p,i)
        rows.append(dict(id=i["id"],invoice_ref=i["invoice_ref"],vendor=i["vendor"],issued=i["issued"],currency=i["currency"],amount=gross,remaining=gross-net,eligible=err is None,reason=err or "eligible for human confirmation",reference_match=i["ref_key"]==p["ref_key"]))
    return sorted(rows,key=lambda r:(not r["eligible"],not r["reference_match"],r["remaining"]!=abs(p["amount"]),r["issued"],r["id"]))
def decide(conn,pid,outcome,iid=None,note=""):
    note=clean(note,"review note")
    with txn(conn):
        p=conn.execute("SELECT * FROM payment WHERE id=?",(pid,)).fetchone()
        if not p: raise InputError("unknown payment row")
        if outcome=="reopen":
            if p["status"]=="review": raise InputError("already in review")
            if p["invoice_id"] is not None:
                # Removing a prior payment must not leave a later refund
                # unsupported; remove dependent refunds first.
                running=0;gross,_=balance(conn,p["invoice_id"])
                for r in conn.execute("SELECT amount FROM payment WHERE invoice_id=? AND id!=? ORDER BY paid_on,id",(p["invoice_id"],pid)):
                    running+=r["amount"]
                    if running<0 or running>gross: raise InputError("reopen dependent allocation(s) first to preserve chronological balance")
            conn.execute("UPDATE payment SET status='review',invoice_id=NULL,reason=?,held=1 WHERE id=?",("reopened: "+note,pid));audit(conn,"reopen",pid,p["invoice_id"],note);return
        if p["status"]!="review": raise InputError("payment is already decided; reopen it first")
        if outcome=="exclude":
            conn.execute("UPDATE payment SET status='excluded',reason=?,held=0 WHERE id=?",(note,pid));audit(conn,"exclude",pid,note=note);return
        if outcome!="match" or iid is None: raise InputError("choose match, exclude or reopen")
        i=conn.execute("SELECT * FROM invoice WHERE id=?",(iid,)).fetchone()
        if not i: raise InputError("unknown invoice row")
        match(conn,p,i,"manual",note)

def _snapshot(conn):
    invoices=[dict(r) for r in conn.execute("""SELECT i.*,COALESCE(SUM(p.amount),0) AS allocated, i.amount-COALESCE(SUM(p.amount),0) AS remaining
    FROM invoice i LEFT JOIN payment p ON p.invoice_id=i.id GROUP BY i.id ORDER BY i.id""")]
    for i in invoices:
        i["status"]="duplicate" if i["duplicate"] else "paid" if i["remaining"]==0 else "partial" if i["allocated"]>0 else "open"
    payments=[dict(r) for r in conn.execute("SELECT * FROM payment ORDER BY id")]
    audits=[dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY id")]
    summaries={}
    for cur in sorted({r["currency"] for r in invoices+payments}):
        ii=[r for r in invoices if r["currency"]==cur];pp=[r for r in payments if r["currency"]==cur]
        valid=[r for r in ii if not r["duplicate"]]
        s={"currency":cur,"invoice_rows":len(ii),"invoice_duplicate_rows":sum(r["duplicate"] for r in ii),
           "invoice_total":sum(r["amount"] for r in valid),"allocated":sum(r["allocated"] for r in valid),
           "outstanding":sum(r["remaining"] for r in valid),"quarantined_invoice":sum(r["amount"] for r in ii if r["duplicate"]),
           "payment_total":sum(r["amount"] for r in pp)}
        for status in ("auto","manual","review","excluded"):
            s[status+"_count"]=sum(r["status"]==status for r in pp)
            s[status+"_net"]=sum(r["amount"] for r in pp if r["status"]==status)
        assert s["invoice_total"]==s["outstanding"]+s["allocated"] and s["payment_total"]==sum(s[k+"_net"] for k in ("auto","manual","review","excluded")) and s["allocated"]==s["auto_net"]+s["manual_net"]
        summaries[cur]=s
    return {"batch":dict(r) if (r:=conn.execute("SELECT * FROM batch").fetchone()) else None,"summary":summaries,"invoices":invoices,"payments":payments,"audit":audits}

def snapshot(conn):
    if conn.in_transaction:return _snapshot(conn)
    conn.execute("BEGIN")
    try:return _snapshot(conn)
    finally:conn.rollback()

def safe_cell(v):
    if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")): return "'"+v
    return v
def csv_bytes(records,fields,money_fields=()):
    buf=io.StringIO(newline="")
    writer=csv.DictWriter(buf,fieldnames=fields,extrasaction="ignore");writer.writeheader()
    for row in records: writer.writerow({k:money(row[k]) if k in money_fields else safe_cell(row.get(k,"")) for k in fields})
    return buf.getvalue().encode("utf-8")
def export_files(conn):
    s=snapshot(conn)
    return {
      "invoice_balances.csv":csv_bytes(s["invoices"],["id","line","vendor","invoice_ref","issued","currency","amount","allocated","remaining","status"],("amount","allocated","remaining")),
      "payment_review.csv":csv_bytes(s["payments"],["id","line","payment_ref","vendor","paid_on","currency","amount","invoice_ref","status","reason","invoice_id"],("amount",)),
      "audit.csv":csv_bytes(s["audit"],["id","at","event","payment_id","invoice_id","note"]),
      "summary.json":json.dumps(s["summary"],indent=2).encode()+b"\n"
    }
