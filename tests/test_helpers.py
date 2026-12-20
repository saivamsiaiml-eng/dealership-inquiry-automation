from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from dealership_inquiry import _fill_inquiry_form, _infer_zip, normalize_url, run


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
                    "/denied": "Access Denied. You don't have permission to access this page.",
                    "/new-inventory": (
                        '<article><p>2026 New Model A</p>'
                        '<a href="/inventory/search?model=model-a&type=new">'
                        '2026 New Model A, 3 Vehicles available</a></article>'
                    ),
                    "/inventory/search": (
                        '<a role="link" onclick="window.location.href=\'/vehicle/model-a\'; return false">'
                        '2026 New Model A - See vehicle detalis</a>'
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
                self._respond(pages.get(urlsplit(self.path).path, "Not found"))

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

    def test_reports_access_denial_instead_of_claiming_no_inventory(self):
        homepage = f"http://127.0.0.1:{self.server.server_port}/denied"
        result = run(homepage, zip_code=None, headless=True)

        self.assertEqual(result.status, "blocked")
        self.assertIn("denied browser access", result.message)


class ContactConsentTests(unittest.TestCase):
    def test_infers_zip_from_dealership_address(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content("<p>Sales: 10287 Fairfax Blvd. Fairfax, VA 22030</p>")
                self.assertEqual(_infer_zip(page), "22030")
            finally:
                browser.close()

    def test_does_not_submit_phone_when_form_requires_marketing_contact_consent(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <div role="dialog">
                      <input placeholder="First Name">
                      <input placeholder="Last Name">
                      <input placeholder="Email" type="email">
                      <input placeholder="Phone" type="tel">
                      <button>Submit</button>
                      <p>Adding a phone number means you agree to marketing calls
                      and text messages.</p>
                    </div>
                    """
                )
                submitted, message = _fill_inquiry_form(page, "22030")

                self.assertFalse(submitted)
                self.assertIn("marketing calls or texts", message)
                self.assertEqual(page.locator("input[placeholder='Phone']").input_value(), "")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
