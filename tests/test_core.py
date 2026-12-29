import csv
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from vendorclose.core import connect, import_batch, reconcile, snapshot, decide, candidates, export_files, InputError, parse, money

ROOT=Path(__file__).resolve().parents[1]
INVS=(ROOT/"examples/invoices.csv").read_bytes()
PAYS=(ROOT/"examples/payments.csv").read_bytes()

def invoice(rows):
    return ("vendor,invoice_id,issued,currency,amount\n"+rows+"\n").encode()
def payment(rows):
    return ("payment_id,vendor,date,currency,amount,invoice_ref\n"+rows+"\n").encode()

class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/"case.sqlite";self.c=connect(self.db)
    def tearDown(self):self.c.close();self.tmp.cleanup()
    def load(self):import_batch(self.c,INVS,PAYS);return snapshot(self.c)
    def test_fixture_totals_exact(self):
        s=self.load();self.assertEqual((len(s["invoices"]),len(s["payments"])),(11,16))
        self.assertEqual((s["summary"]["INR"]["invoice_total"],s["summary"]["INR"]["allocated"],s["summary"]["INR"]["outstanding"]),(3500000,2260000,1240000))
        self.assertEqual((s["summary"]["USD"]["invoice_total"],s["summary"]["USD"]["allocated"],s["summary"]["USD"]["outstanding"]),(140000,100000,40000))
        self.assertEqual(sum(r["status"]=="review" for r in s["payments"]),8)
    def test_two_payments_settle_one_invoice(self):
        self.assertEqual(self.load()["invoices"][0]["status"],"paid")
    def test_partial_payment_and_refund(self):
        s=self.load();self.assertEqual((s["invoices"][1]["remaining"],s["invoices"][2]["remaining"]),(300000,100000))
    def test_duplicate_invoices_all_quarantined(self):
        s=self.load();self.assertEqual([i["duplicate"] for i in s["invoices"][5:7]],[1,1])
        self.assertEqual(s["summary"]["INR"]["quarantined_invoice"],1200000)
        self.assertEqual(s["payments"][6]["status"],"review")
    def test_duplicate_payments_all_quarantined(self):
        s=self.load();self.assertEqual([(p["duplicate"],p["status"]) for p in s["payments"][7:9]],[(1,"review"),(1,"review")])
        with self.assertRaisesRegex(InputError,"duplicate payment"):decide(self.c,8,"match",8,"Bank trace checked")
    def test_ambiguous_payment_has_two_candidates_and_no_auto(self):
        s=self.load();self.assertEqual(s["payments"][5]["status"],"review")
        eligible=[x for x in candidates(self.c,6) if x["eligible"]]
        self.assertEqual([x["id"] for x in eligible],[4,5])
    def test_exact_reference_overpayment_remains_unallocated(self):
        s=self.load();self.assertIn("exceeds",s["payments"][9]["reason"]);self.assertEqual(s["payments"][10]["status"],"auto")
    def test_cross_currency_prevented(self):
        s=self.load();self.assertEqual(s["payments"][13]["reason"],"currency mismatch")
        with self.assertRaisesRegex(InputError,"currency mismatch"):decide(self.c,14,"match",11,"Unsafe attempted cross currency")
    def test_no_prior_refund(self):
        s=self.load();self.assertIn("refund exceeds",s["payments"][15]["reason"])
        with self.assertRaisesRegex(InputError,"refund exceeds"):decide(self.c,16,"match",11,"Refund without paid history")
    def test_manual_decision_updates_exact_balances(self):
        initial=self.load();decide(self.c,6,"match",4,"Remittance advice confirms CT-202")
        s=snapshot(self.c);self.assertEqual((s["summary"]["INR"]["allocated"],s["summary"]["INR"]["outstanding"]),(2560000,940000))
        self.assertEqual(s["invoices"][3]["status"],"paid")
        self.assertEqual(s["audit"][-1]["event"],"match_manual")
        self.assertEqual(s["summary"]["USD"],initial["summary"]["USD"])
    def test_no_silent_double_decision(self):
        self.load();decide(self.c,6,"match",4,"Advice confirms")
        with self.assertRaises(InputError):decide(self.c,6,"match",5,"Second decision")
    def test_reopen_holds_manual_review_and_audit(self):
        self.load();decide(self.c,6,"match",4,"Advice confirms");decide(self.c,6,"reopen",note="Advice withdrawn");reconcile(self.c)
        s=snapshot(self.c);self.assertEqual(s["payments"][5]["status"],"review");self.assertEqual(s["invoices"][3]["remaining"],300000)
        self.assertEqual([x["event"] for x in s["audit"][-2:]],["match_manual","reopen"])
    def test_reopen_auto_match_preserves_review_hold(self):
        self.load();decide(self.c,1,"reopen",note="Trace disputed");reconcile(self.c);self.assertEqual(snapshot(self.c)["payments"][0]["status"],"review")
    def test_reopen_chronological_refund_constraint(self):
        self.load()
        with self.assertRaisesRegex(InputError,"dependent"):decide(self.c,4,"reopen",note="Would leave negative allocation")
        decide(self.c,5,"reopen",note="Remove refund first");decide(self.c,4,"reopen",note="Now remove payment")
        self.assertEqual(snapshot(self.c)["invoices"][2]["remaining"],800000)
    def test_export_preserves_excluded_payment_and_audit(self):
        self.load();decide(self.c,8,"exclude",note="Duplicate export row; no bank posting")
        s=snapshot(self.c);self.assertEqual(s["summary"]["INR"]["excluded_net"],240000)
        exports=export_files(self.c);payments=list(csv.DictReader(io.StringIO(exports["payment_review.csv"].decode())))
        self.assertEqual(payments[7]["status"],"excluded");self.assertEqual(payments[7]["amount"],"2400.00")
        self.assertEqual(len(exports),4)
    def test_duplicate_batch_reimport_idempotent(self):
        before=self.load();self.assertFalse(import_batch(self.c,INVS,PAYS));reconcile(self.c);self.assertEqual(snapshot(self.c),before)
    def test_changed_batch_rejected_no_mutation(self):
        before=self.load()
        with self.assertRaises(InputError):import_batch(self.c,INVS,PAYS.replace(b"550.00",b"551.00"))
        self.assertEqual(before,snapshot(self.c))
    def test_invalid_input_is_atomic(self):
        with self.assertRaises(InputError):import_batch(self.c,INVS,PAYS.replace(b"550.00",b"550.001"))
        self.assertIsNone(snapshot(self.c)["batch"])
        self.assertEqual(snapshot(self.c)["payments"],[])
    def test_invalid_headers_and_shape(self):
        for raw in (b"vendor,amount\nA,3",b"vendor,invoice_id,issued,currency,amount\nA,I,2026-01-01,USD,3,extra",b"vendor,invoice_id,issued,currency,amount\nA,I,2026-01-01,USD",b"vendor,vendor,invoice_id,issued,currency,amount\nA,A,I,2026-01-01,USD,3"):
            with self.subTest(raw=raw),self.assertRaises(InputError):parse(raw,True)
    def test_invalid_dates_and_money(self):
        for amount,date in (("NaN","2026-01-01"),("1e3","2026-01-01"),("-1","2026-01-01"),("0","2026-01-01"),("1.111","2026-01-01"),("1","2026-02-30"),("1","20260101")):
            with self.subTest(amount=amount,date=date),self.assertRaises(InputError):parse(invoice(f"A,I,{date},USD,{amount}"),True)
    def test_prepayment_stays_review(self):
        import_batch(self.c,invoice("A,I,2026-01-02,USD,20"),payment("P,A,2026-01-01,USD,20,I"))
        self.assertEqual(snapshot(self.c)["payments"][0]["reason"],"payment predates invoice")
    def test_casefold_normalization_retains_source_text(self):
        import_batch(self.c,invoice("Vendor,ABC,2026-01-01,USD,2"),payment("P, VENDOR ,2026-01-02,usd,2,aBc"))
        s=snapshot(self.c);self.assertEqual(s["payments"][0]["status"],"auto");self.assertEqual(s["payments"][0]["invoice_ref"],"aBc")
    def test_payment_ref_other_vendor_not_auto(self):
        import_batch(self.c,invoice("A,I,2026-01-01,USD,2"),payment("P,B,2026-01-02,USD,2,I"))
        self.assertEqual(snapshot(self.c)["payments"][0]["status"],"review")
    def test_chronological_manual_reject_prior_refund(self):
        import_batch(self.c,invoice("A,I,2026-01-01,USD,100"),payment("P1,A,2026-01-03,USD,30,I\nP2,A,2026-01-02,USD,-10,"))
        with self.assertRaisesRegex(InputError,"prior"):decide(self.c,2,"match",1,"Earlier refund")
    def test_exact_integer_cents(self):
        import_batch(self.c,invoice("A,I,2026-01-01,USD,0.30"),payment("P1,A,2026-01-03,USD,0.10,I\nP2,A,2026-01-04,USD,0.20,I"))
        self.assertEqual(snapshot(self.c)["invoices"][0]["remaining"],0)
    def test_csv_formula_injection_mitigated(self):
        import_batch(self.c,invoice("=formula,I,2026-01-01,USD,2"),payment("P,=formula,2026-01-02,USD,2,I"))
        exp=export_files(self.c);row=next(csv.DictReader(io.StringIO(exp["invoice_balances.csv"].decode())))
        self.assertEqual(row["vendor"],"'=formula")
    def test_concurrent_review_atomic(self):
        self.load();barrier=threading.Barrier(2);result=[]
        def run(inv):
            c=connect(self.db);barrier.wait()
            try:decide(c,6,"match",inv,"Remittance inspected");result.append("ok")
            except InputError:result.append("rejected")
            finally:c.close()
        a=threading.Thread(target=run,args=(4,));b=threading.Thread(target=run,args=(5,));a.start();b.start();a.join();b.join()
        self.assertCountEqual(result,["ok","rejected"]);self.assertEqual(sum(x["event"]=="match_manual" for x in snapshot(self.c)["audit"]),1)
    def test_invalid_manual_note(self):
        self.load()
        for note in (""," "*7,"a"*181,"a\nb"):
            with self.assertRaises(InputError):decide(self.c,6,"match",4,note)

if __name__=="__main__":unittest.main()
