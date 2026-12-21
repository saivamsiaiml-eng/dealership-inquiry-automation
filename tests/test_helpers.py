import json
import os
import sys
from contextlib import redirect_stdout
from io import StringIO
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from dealership_inquiry import (
    _authorized_host,
    _fill_inquiry_form,
    _infer_zip,
    _find_inquiry_form,
    Result,
    main,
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


class CliConfigurationTests(unittest.TestCase):
    def test_homepage_only_cli_uses_preconfigured_domains_and_no_zip_override(self):
        stub_result = Result(
            status="blocked",
            message="Expected stub result.",
            homepage="https://dealer.example",
        )
        with (
            patch.dict(
                os.environ,
                {"DEALERSHIP_INQUIRY_AUTHORIZED_DOMAINS": "dealer.example, inventory.example"},
            ),
            patch.object(sys, "argv", ["dealership_inquiry.py", "https://dealer.example"]),
            patch("dealership_inquiry.run", return_value=stub_result) as run_mock,
            redirect_stdout(StringIO()),
        ):
            main()

        args, kwargs = run_mock.call_args
        self.assertEqual(args[0], "https://dealer.example")
        self.assertIsNone(args[1])
        self.assertEqual(
            kwargs["authorized_domains"],
            {"dealer.example", "inventory.example"},
        )

    def test_external_homepage_remains_blocked_without_preconfigured_domain(self):
        output = StringIO()
        with (
            patch.dict(os.environ, {"DEALERSHIP_INQUIRY_AUTHORIZED_DOMAINS": ""}),
            patch.object(sys, "argv", ["dealership_inquiry.py", "https://dealer.example"]),
            patch(
                "dealership_inquiry._report",
                side_effect=lambda result, report_path: result,
            ),
            redirect_stdout(output),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "BLOCKED")

    def test_cli_serializes_startup_failures_as_failed(self):
        output = StringIO()
        with (
            patch.object(sys, "argv", ["dealership_inquiry.py", "https://dealer.example"]),
            patch("dealership_inquiry.run", side_effect=ValueError("Invalid input.")),
            redirect_stdout(output),
        ):
            exit_code = main()

        self.assertEqual(exit_code, 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "FAILED")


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
                        '<article><h2>2026 New Model A</h2>'
                        '<a href="/vehicle/model-a?type=new&vin=VIN-A">'
                        '2026 New Model A - View Details</a></article>'
                    ),
                    "/vehicle/model-a": (
                        '<h1>2026 New Model A</h1>'
                        '<form method="post" action="/submit">'
                        '<input type="hidden" name="vehicle" value="2026 New Model A">'
                        '<input type="hidden" name="vin" value="VIN-A">'
                        '<input name="firstName" placeholder="First name" required>'
                        '<input name="lastName" placeholder="Last name" required>'
                        '<input name="phone" type="tel" required>'
                        '<input name="email" type="email" required>'
                        '<input name="zip" placeholder="ZIP" required>'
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
        cls.temp_dir = TemporaryDirectory()
        cls.server_thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join()
        cls.temp_dir.cleanup()

    def test_discovers_vehicle_submits_lead_and_reports_receipt(self):
        homepage = f"http://127.0.0.1:{self.server.server_port}/"
        result = run(
            homepage,
            zip_code="20147",
            headless=True,
            state_path=Path(self.temp_dir.name) / "attempts.sqlite3",
        )

        self.assertEqual(result.status, "confirmed", result.message)
        self.assertEqual(result.inventory, f"http://127.0.0.1:{self.server.server_port}/new-inventory")
        self.assertIn("/vehicle/model-a", result.vehicle)
        self.assertEqual(self.handler.submitted_fields["firstName"], ["Test"])
        self.assertEqual(self.handler.submitted_fields["lastName"], ["Lead"])
        self.assertEqual(self.handler.submitted_fields["phone"], ["847-654-3210"])
        self.assertEqual(self.handler.submitted_fields["email"], ["test@gmail.com"])
        self.assertEqual(self.handler.submitted_fields["zip"], ["20147"])
        self.assertEqual(result.duration_seconds > 0, True)

    def test_reports_access_denial_instead_of_claiming_no_inventory(self):
        homepage = f"http://127.0.0.1:{self.server.server_port}/denied"
        result = run(
            homepage,
            zip_code=None,
            headless=True,
            state_path=Path(self.temp_dir.name) / "denied.sqlite3",
        )

        self.assertEqual(result.status, "blocked")
        self.assertIn("denied browser access", result.message)

    def test_external_host_requires_explicit_domain_authorization(self):
        self.assertFalse(_authorized_host("dealer.example", None))
        self.assertTrue(_authorized_host("www.dealer.example", {"dealer.example"}))

    def test_inquiry_form_must_match_vehicle_identity(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <h1>2026 Model A</h1>
                    <form>
                      <input type="hidden" name="vehicle" value="2026 Model B">
                      <input name="firstName"><input name="lastName">
                      <input name="phone"><input name="email" type="email">
                    </form>
                    """
                )
                self.assertIsNone(_find_inquiry_form(page, "2026 model a"))
            finally:
                browser.close()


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

    def test_ignores_invalid_state_code_and_accepts_zip_plus_four(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    "<p>Example ZZ 99999. Dealership: Fairfax, VA 22030-1234</p>"
                )
                self.assertEqual(_infer_zip(page), "22030")
            finally:
                browser.close()

    def test_infers_zip_from_structured_business_data(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <script type="application/ld+json">
                    {"@type":"AutoDealer","address":{
                      "@type":"PostalAddress","postalCode":"20147-1234"
                    }}
                    </script>
                    """
                )
                self.assertEqual(_infer_zip(page), "20147")
            finally:
                browser.close()

    def test_prioritizes_dealer_address_over_unrelated_structured_postal_code(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <script type="application/ld+json">
                    {"@graph":[
                      {"@type":"AutoDealer","address":{
                        "@type":"PostalAddress","postalCode":"20147"
                      }},
                      {"@type":"Review","postalCode":"90210"}
                    ]}
                    </script>
                    """
                )
                self.assertEqual(_infer_zip(page), "20147")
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

    def test_detects_marketing_phone_disclosure_outside_form(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <p>By providing your phone number, you agree to receive
                    marketing calls and text messages.</p>
                    <form>
                      <input placeholder="First Name">
                      <input placeholder="Last Name">
                      <input placeholder="Email" type="email">
                      <input placeholder="Phone" type="tel">
                      <button>Submit</button>
                    </form>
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
