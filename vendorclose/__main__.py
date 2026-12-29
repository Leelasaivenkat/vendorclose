"""Run with python -m vendorclose."""
import argparse
import json
import sys
from pathlib import Path
from .core import connect, import_batch, reconcile, snapshot, decide, candidates, export_files, money, InputError, MAX_BYTES

def bounded(path):
    with open(path,"rb") as f: raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES: raise InputError("CSV exceeds 8 MB")
    return raw

def main(argv=None):
    parser=argparse.ArgumentParser(prog="vendorclose",description="Local invoice/payment reconciliation. No payments are sent.")
    parser.add_argument("--db",default="vendorclose.sqlite3",help="single-batch SQLite file")
    sub=parser.add_subparsers(dest="command",required=True)
    p=sub.add_parser("import",help="import two UTF-8 CSV exports, validate, auto-match exact references")
    p.add_argument("invoices");p.add_argument("payments")
    sub.add_parser("reconcile",help="retry exact-reference matches that remain eligible")
    p=sub.add_parser("summary");p.add_argument("--json",action="store_true")
    sub.add_parser("review",help="show unresolved payment row IDs")
    p=sub.add_parser("candidates");p.add_argument("payment",type=int)
    p=sub.add_parser("match");p.add_argument("payment",type=int);p.add_argument("invoice",type=int);p.add_argument("--note",required=True)
    for name in ("exclude","reopen"):
        p=sub.add_parser(name);p.add_argument("payment",type=int);p.add_argument("--note",required=True)
    p=sub.add_parser("export");p.add_argument("directory",help="new or empty output directory")
    p=sub.add_parser("serve");p.add_argument("--port",type=int,default=8765)
    args=parser.parse_args(argv)
    try:
        if args.command=="serve":
            from .web import serve
            serve(args.db,args.port);return 0
        conn=connect(args.db)
        try:
            if args.command=="import":
                new=import_batch(conn,bounded(args.invoices),bounded(args.payments));print("Imported and reconciled." if new else "Identical batch already imported; no new rows or audit events.")
            elif args.command=="reconcile": reconcile(conn);print("Reconciliation complete.")
            elif args.command=="summary":
                s=snapshot(conn)["summary"]
                if args.json:print(json.dumps(s,indent=2))
                else:
                    for cur,r in s.items():
                        print(f"{cur}: invoice {money(r['invoice_total'])} | allocated {money(r['allocated'])} | outstanding {money(r['outstanding'])} | review {r['review_count']} rows")
                        print(f"  Quarantined invoice rows: {r['invoice_duplicate_rows']}; excluded payment rows: {r['excluded_count']}")
            elif args.command=="review":
                for p in snapshot(conn)["payments"]:
                    if p["status"]=="review": print(f"#{p['id']} {p['payment_ref']} | {p['vendor']} | {p['currency']} {money(p['amount'])} | {p['reason']}")
            elif args.command=="candidates":
                for i in candidates(conn,args.payment):print(f"#{i['id']} {i['invoice_ref']} | {i['currency']} {money(i['remaining'])} remaining | {i['reason']}")
            elif args.command in ("match","exclude","reopen"):
                decide(conn,args.payment,args.command,getattr(args,"invoice",None),args.note);print("Decision recorded in audit.")
            elif args.command=="export":
                output=Path(args.directory)
                if output.exists() and (not output.is_dir() or list(output.iterdir())):raise InputError("export directory must be new or empty; will not overwrite")
                output.mkdir(parents=True,exist_ok=True)
                for name,data in export_files(conn).items():
                    with (output/name).open("xb") as f:f.write(data)
                print("Exported 4 files to "+str(output))
        finally:conn.close()
        return 0
    except (InputError,OSError,ValueError) as exc:print("Error: "+str(exc),file=sys.stderr);return 2

if __name__=="__main__":raise SystemExit(main())
