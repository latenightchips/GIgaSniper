import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import gigasniper as g

def card(code="1769424", name="Lenovo ThinkPad X280", ram=16, price="3 960", stock="Skladem > 3 ks"):
    specs = f"Intel Core i5 8350U 1.7 GHz, {ram} GB, 256 GB SSD, Intel UHD Graphics 620"
    return {"name":name, "specs":specs, "url":f"https://www.gigacomputer.cz/zbozi/{code}-x280.html",
            "text":f"{name}\n{specs}\n{price},-\ns DPH\n{stock}\nKód:{code}"}

class Tests(unittest.TestCase):
    def test_match(self):
        self.assertEqual(g.parse_rows([card()])["1769424"]["price"], 3960)
    def test_filters(self):
        for args in ({"ram":8}, {"price":"4 001"}, {"stock":"Není skladem"}, {"stock":"Skladem 0 ks"}, {"name":"Niceboy ORYX X220 Iris"}):
            self.assertEqual(g.parse_rows([card(**args)]), {})
    def test_boundary(self):
        self.assertEqual(len(g.parse_rows([card(price="4 000")])), 1)
    def test_multiple(self):
        self.assertEqual(len(g.parse_rows([card(),card(code="1769425")])), 2)
    def test_unknown(self):
        for row in (card(stock="??"), card(ram="??"), card(price="??")):
            with self.assertRaises(g.MonitorError):
                g.parse_rows([row])
    def test_empty(self):
        self.assertEqual(g.parse_rows([],empty=True), {})
    def test_failed_load(self):
        with self.assertRaises(g.MonitorError):
            g.parse_rows([])
    def test_count_pagination_duplicate(self):
        for rows, kw in (([card()], {"count":2}), ([card()], {"pagination":True}), ([card(), card()], {})):
            with self.assertRaises(g.MonitorError):
                g.parse_rows(rows,**kw)
    def test_conflicting_empty(self):
        with self.assertRaises(g.MonitorError):
            g.parse_rows([card()],empty=True)
    def test_validation(self):
        row=card()
        row["url"]="https://example.com/zbozi/1769424-x280.html"
        with self.assertRaises(g.MonitorError):
            g.parse_rows([row])
        self.assertTrue(g.webhook_valid("https://discord.com/api/webhooks/123/abc_def"))
        self.assertFalse(g.webhook_valid("https://discord.com.evil/api/webhooks/123/abc"))
    def test_retry_after(self):
        self.assertEqual(g.retry_seconds("5000"),5000)
        self.assertEqual(g.retry_seconds("10"),3600)
    def test_denial(self):
        with self.assertRaises(g.Denied):
            g.handle_http(403)
        with self.assertRaises(g.RetryLater):
            g.handle_http(429)
    def test_dedup_price_drop_restock(self):
        with tempfile.TemporaryDirectory() as d, patch.object(g,"send") as send:
            p=Path(d)/"state.json"; state={"sent":{},"not_before":0,"blocked":False}
            for price in ("3 960","3 960","3 800"):
                g.alert_pass(g.parse_rows([card(price=price)]),"fake",state,p)
            self.assertEqual(send.call_count,2)
            g.alert_pass({},"fake",state,p)
            g.alert_pass(g.parse_rows([card()]),"fake",state,p)
            self.assertEqual(send.call_count,3)
            self.assertEqual(g.load_state(p),state)
    def test_send_failure_keeps_unsent(self):
        with tempfile.TemporaryDirectory() as d, patch.object(g,"send",side_effect=g.MonitorError("failed")):
            p=Path(d)/"state.json"; state={"sent":{},"not_before":0,"blocked":False}
            with self.assertRaises(g.MonitorError):
                g.alert_pass(g.parse_rows([card()]),"fake",state,p)
            self.assertEqual(g.load_state(p)["sent"],{})
    def test_monitor_denial_persisted(self):
        with tempfile.TemporaryDirectory() as d, patch.object(g,"live_scan",side_effect=g.Denied("denied")):
            p=Path(d)/"state.json"; g.save_state({"sent":{},"not_before":0,"blocked":False},p)
            with self.assertRaises(g.Denied):
                g.run("monitor",1200,"https://discord.com/api/webhooks/123/abc",p)
            self.assertTrue(g.load_state(p)["blocked"])
    def test_dry_run_no_state(self):
        with tempfile.TemporaryDirectory() as d, patch.object(g,"live_scan",return_value={}), patch.object(g,"send") as send:
            p=Path(d)/"state.json"
            g.run("check",1200,"",p)
            self.assertFalse(p.exists())
            send.assert_not_called()

if __name__=="__main__":
    unittest.main()
