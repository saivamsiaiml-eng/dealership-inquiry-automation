from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
from urllib.parse import parse_qs

from dealership_inquiry import (
    normalize_url,
    run,
)


class NormalizeUrlTests(unittest.TestCase):
    def test_adds_https_when_scheme_is_missing(self):
        self.assertEqual(normalize_url("dealer.example"), "https://dealer.example")

    def test_preserves_an_explicit_http_url(self):
        self.assertEqual(normalize_url("http://dealer.example"), "http://dealer.example")

    def test_rejects_empty_or_invalid_urls(self):
        for value in ("", "ftp://dealer.example", "not a url"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_url(value)


class DealershipFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            submitted_fields = {}

            def do_GET(self):
                pages = {
                    "/": '<a href="/new-inventory">New Vehicle Inventory</a>',
                    "/new-inventory": (
                        '<article><p>2026 New Model A</p>'
                        '<a href="/vehicle/model-a">View Details</a></article>'
                    ),
                    "/vehicle/model-a": (
                        '<form method="post" action="/submit">'
                        '<input name="firstName" placeholder="First name" required>'
                        '<input name="lastName" placeholder="Last name" required>'
                        '<input name="phone" type="tel" required>'
                        '<input name="email" type="email" required>'
                        '<button type="submit">Send Inquiry</button></form>'
                    ),
                }
                self._respond(pages.get(self.path, "Not found"))

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                Handler.submitted_fields = parse_qs(body)
                self._respond("Your inquiry has been received.")

            def _respond(self, content):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<html><body>{content}</body></html>".encode())

            def log_message(self, format, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.handler = Handler
        cls.server_thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join()

    def test_discovers_vehicle_submits_lead_and_reports_receipt(self):
        homepage = f"http://127.0.0.1:{self.server.server_port}/"
        result = run(homepage, zip_code=None, headless=True)

        self.assertEqual(result.status, "confirmed")
        self.assertEqual(result.inventory, f"http://127.0.0.1:{self.server.server_port}/new-inventory")
        self.assertEqual(result.vehicle, f"http://127.0.0.1:{self.server.server_port}/vehicle/model-a")
        self.assertEqual(self.handler.submitted_fields["firstName"], ["Test"])
        self.assertEqual(self.handler.submitted_fields["lastName"], ["Lead"])
        self.assertEqual(self.handler.submitted_fields["phone"], ["847-654-3210"])
        self.assertEqual(self.handler.submitted_fields["email"], ["test@gmail.com"])


if __name__ == "__main__":
    unittest.main()
