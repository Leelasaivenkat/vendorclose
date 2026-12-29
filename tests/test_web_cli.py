import csv
import http.client
import io
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode
from http.server import ThreadingHTTPServer
from vendorclose.core import connect,import_batch,snapshot
from vendorclose.web import handler
ROOT=Path(__file__).resolve().parents[1]

class HTTPJourney(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/"case.sqlite"
        c=connect(self.db);import_batch(c,(ROOT/"examples/invoices.csv").read_bytes(),(ROOT/"examples/payments.csv").read_bytes());c.close()
        self.token="test-token";self.server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,self.token))
        self.t=threading.Thread(target=self.server.serve_forever,daemon=True);self.t.start()
    def tearDown(self):self.server.shutdown();self.server.server_close();self.t.join();self.tmp.cleanup()
    def request(self,method,path,body=None,headers=None):
        c=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=3)
        c.request(method,path,body,headers or {});r=c.getresponse();result=(r.status,r.read(),dict(r.getheaders()));c.close();return result
    def post(self,pid,action,**kw):
        payload={"token":self.token,"pid":pid,"action":action,"note":"Remittance checked",**kw}
        return self.request("POST","/decision",urlencode(payload),{"Content-Type":"application/x-www-form-urlencoded"})
    def test_complete_web_review_export_journey(self):
        code,body,headers=self.request("GET","/");self.assertEqual(code,200);self.assertIn(b"22600.00",body);self.assertIn(b"12400.00",body)
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        code,body,_=self.request("GET","/review");self.assertIn(b"P-006",body);self.assertNotIn(b"P-001",body)
        code,body,_=self.request("GET","/payment?id=6");self.assertIn(b"CT-202",body);self.assertIn(b"CT-203",body);self.assertIn(b"test-token",body)
        code,_,headers=self.post(6,"match",iid=4);self.assertEqual(code,303);self.assertEqual(headers["Location"],"/payment?id=6")
        self.assertIn(b"25600.00",self.request("GET","/")[1]);self.assertIn(b"9400.00",self.request("GET","/")[1])
        self.assertNotIn(b"P-006",self.request("GET","/review")[1])
        self.assertIn(b"match_manual",self.request("GET","/audit")[1])
        code,body,headers=self.request("GET","/download/payment_review.csv");self.assertEqual(code,200);self.assertIn("attachment",headers["Content-Disposition"])
        rows=list(csv.DictReader(io.StringIO(body.decode())));self.assertEqual(rows[5]["status"],"manual")
        self.assertEqual(json.loads(self.request("GET","/download/summary.json")[1])["INR"]["outstanding"],940000)
    def test_csrf_and_host_rejected(self):
        self.assertEqual(self.post(6,"match",iid=4,token="wrong")[0],403)
        self.assertEqual(self.request("GET","/",headers={"Host":"malicious.example"})[0],403)
        body=urlencode({"token":self.token,"pid":6,"action":"match","iid":4,"note":"bad origin"})
        self.assertEqual(self.request("POST","/decision",body,{"Content-Type":"application/x-www-form-urlencoded","Origin":"https://malicious.example"})[0],403)
        self.assertIn(b"P-006",self.request("GET","/review")[1])
    def test_stale_and_invalid_review_rejected(self):
        self.assertEqual(self.post(6,"match",iid=4)[0],303)
        self.assertEqual(self.post(6,"match",iid=5)[0],400)
        self.assertEqual(self.post(8,"match",iid=8)[0],400)
        self.assertEqual(self.post(6,"reopen")[0],303)
        self.assertIn(b"P-006",self.request("GET","/review")[1])
    def test_no_arbitrary_file_download(self):
        for path in ("/download/..%2fcase.sqlite","/download/case.sqlite","/not-a-route"):
            self.assertEqual(self.request("GET",path)[0],404)
    def test_escaped_note(self):
        self.assertEqual(self.post(6,"match",iid=4,note="<script>alert(1)</script>")[0],303)
        _,body,_=self.request("GET","/audit")
        self.assertIn(b"&lt;script&gt;",body);self.assertNotIn(b"<script>",body)

class CliJourney(unittest.TestCase):
    def test_actual_cli_fresh_db_and_export(self):
        with tempfile.TemporaryDirectory() as temp:
            temp=Path(temp);db=temp/"sample.sqlite";destination=temp/"reports"
            def run(*args,expect=0):
                p=subprocess.run([sys.executable,"-m","vendorclose","--db",str(db),*args],cwd=ROOT,text=True,capture_output=True,timeout=12)
                self.assertEqual(p.returncode,expect,(p.stderr,p.stdout));return p.stdout
            self.assertIn("Imported",run("import","examples/invoices.csv","examples/payments.csv"))
            self.assertIn("Identical",run("import","examples/invoices.csv","examples/payments.csv"))
            self.assertIn("#6 P-006",run("review"));self.assertIn("#4 CT-202",run("candidates","6"))
            run("match","6","4","--note","Remittance confirmed")
            self.assertEqual(json.loads(run("summary","--json"))["INR"]["outstanding"],940000)
            run("exclude","8","--note","Duplicate export row")
            run("export",str(destination));self.assertEqual(len(list(destination.iterdir())),4)
            run("export",str(destination),expect=2)
            run("reopen","6","--note","Corrected advice")
            self.assertIn("#6 P-006",run("review"))

if __name__=="__main__":unittest.main()
