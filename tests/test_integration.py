import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from dealership_inquiry import run


class DealershipLayoutIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            submissions = {}
            submitted_fields = {}

            def do_GET(self):
                path = urlsplit(self.path).path
                query = parse_qs(urlsplit(self.path).query)
                if path == "/limited":
                    self._respond("Too many requests", status=429)
                    return
                if path == "/forbidden":
                    self._respond("Forbidden", status=403)
                    return
                if path == "/captcha":
                    self._respond(
                        '<a href="/new-inventory?type=new">New Inventory</a>'
                        "<p>Complete captcha to verify you are human.</p>"
                    )
                    return
                if path == "/delayed":
                    self._respond(
                        """<script>
                        setTimeout(() => {
                          document.body.innerHTML =
                            '<a href="/new-inventory?type=new">New Inventory</a>';
                        }, 400);
                        </script>"""
                    )
                    return
                if path == "/delayed-with-used":
                    self._respond(
                        """<a href="/used-inventory?type=used">View Inventory</a>
                        <script>
                        setTimeout(() => {
                          document.body.insertAdjacentHTML(
                            'beforeend',
                            '<a href="/new-inventory?type=new">New Inventory</a>'
                          );
                        }, 400);
                        </script>"""
                    )
                    return
                if path == "/unsafe":
                    self._respond(
                        '<a href="javascript:alert(1)">New Inventory</a>'
                    )
                    return
                if path == "/unsafe-group":
                    self._respond(
                        """<div role="link" onclick="fetch('/submit', {method: 'POST'})">
                        New Inventory</div>"""
                    )
                    return
                if path == "/":
                    layout = query.get("layout", ["standard"])[0]
                    if layout == "inventory-fallback":
                        self._respond(
                            """<article><h2>New vehicle inventory</h2>
                            <a href="javascript:void(0)">Shop new vehicles inventory</a></article>
                            <a href="/new-inventory?type=new&layout=inventory-fallback">New</a>"""
                        )
                        return
                    route = f"/new-inventory?type=new&layout={layout}"
                    if layout == "used-target":
                        route = "/used-inventory?type=used"
                    location = "<p>Fairfax, VA 20147</p>" if layout == "auto-zip" else ""
                    self._respond(f'{location}<a href="{route}">New Inventory</a>')
                    return
                if path in ("/new-inventory", "/used-inventory"):
                    if query.get("layout") == ["group"]:
                        self._respond(
                            """<div role="link" tabindex="0"
                              onclick="window.location.href='/vehicle/model-a?type=new&vin=VIN-A'">
                              2026 Model A View Details</div>"""
                        )
                        return
                    if query.get("layout") == ["delayed-vehicle"]:
                        self._respond(
                            """<article><h2>Used Model B</h2>
                            <a href="/vehicle/model-a?type=used&layout=delayed-vehicle">
                              2025 Model B View Details</a></article>
                            <script>
                            setTimeout(() => {
                              document.body.insertAdjacentHTML('beforeend',
                                '<article><h2>New Model A</h2><a href="/vehicle/model-a?type=new&vin=VIN-A">2026 Model A View Details</a></article>');
                            }, 400);
                            </script>"""
                        )
                        return
                    vehicle_type = (
                        "used"
                        if path == "/used-inventory" or query.get("layout") == ["used-vehicle"]
                        else "new"
                    )
                    self._respond(
                        '<article><h2>2026 New Model A</h2>'
                        f'<a href="/vehicle/model-a?type={vehicle_type}&vin=VIN-A&layout={query.get("layout", ["standard"])[0]}">'
                        "2026 New Model A - View Details</a></article>"
                    )
                    return
                if path == "/embedded-form":
                    if query.get("layout") == ["iframe-parent-only-confirmation"]:
                        form = self._form(
                            "/submit-uncertain",
                            identity="VIN-A",
                        ).replace(
                            '<form method="post"',
                            '<form method="post" onsubmit="parent.postMessage(&quot;widget-toast&quot;, &quot;*&quot;)"',
                        )
                        self._respond(form)
                        return
                    self._respond(self._form("/submit", identity="VIN-A"))
                    return
                if path == "/vehicle/model-a":
                    if query.get("layout") in (
                        ["iframe"],
                        ["iframe-parent-only-confirmation"],
                    ):
                        parent_listener = (
                            """<script>
                            addEventListener('message', event => {
                              if (event.data === 'widget-toast') {
                                document.body.insertAdjacentHTML(
                                  'beforeend', '<p>Your inquiry has been received</p>'
                                );
                              }
                            });
                            </script>"""
                            if query.get("layout")
                            == ["iframe-parent-only-confirmation"]
                            else ""
                        )
                        self._respond(
                            f"""<h1>2026 Model A</h1>{parent_listener}
                            <iframe title="Vehicle Inquiry"
                              src="/embedded-form?vin=VIN-A&layout={query.get("layout", ["iframe"])[0]}"></iframe>"""
                        )
                        return
                    if query.get("layout") == ["mislabelled-used"]:
                        self._respond("<title>Used 2026 Model A</title><h1>Used 2026 Model A</h1>")
                        return
                    if query.get("layout") == ["dialog"]:
                        self._respond(
                            """<h1>2026 Model A</h1>
                            <button onclick="document.querySelector('#dialog').hidden=false">
                              Contact Us</button>
                            <div id="dialog" role="dialog" hidden>
                              <h2>2026 Model A</h2>
                              """
                            + self._form("/submit", identity="VIN-A")
                            + "</div>"
                        )
                        return
                    if query.get("layout") == ["captcha"]:
                        self._respond("<h1>2026 Model A</h1><p>hCaptcha verification required</p>")
                        return
                    if query.get("layout") == ["unrelated"]:
                        identity = "VIN-B"
                    else:
                        identity = "VIN-A"
                    action = {
                        "failed": "/submit-fail",
                        "delayed": "/submit-delayed",
                        "uncertain": "/submit-uncertain",
                        "required": "/submit",
                    }.get(query.get("layout", [""])[0], "/submit")
                    form = self._form(
                        action,
                        identity=identity,
                        missing_required=query.get("layout") == ["required"],
                        aria_required=query.get("layout") == ["aria-required"],
                    )
                    self._respond(f"<h1>2026 Model A</h1>{form}")
                    return
                self._respond("Not found", status=404)

            @staticmethod
            def _form(action, identity="VIN-A", missing_required=False, aria_required=False):
                extra_required = (
                    '<textarea name="trade-in" required></textarea>'
                    if missing_required
                    else '<input name="trade-in" aria-required="true">'
                    if aria_required
                    else ""
                )
                return (
                    f'<form method="post" action="{action}">'
                    f'<input type="hidden" name="vin" value="{identity}">'
                    '<input name="firstName" placeholder="First Name" required>'
                    '<input name="lastName" placeholder="Last Name" required>'
                    '<input name="email" type="email" required>'
                    '<input name="phone" type="tel" required>'
                    '<input name="zip" placeholder="ZIP" required>'
                    f"{extra_required}"
                    '<button type="submit">Submit Inquiry</button></form>'
                )

            def do_POST(self):
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode()
                Handler.submissions[path] = Handler.submissions.get(path, 0) + 1
                Handler.submitted_fields[path] = parse_qs(body)
                if path == "/submit-fail":
                    self._respond("We could not process your request.", status=500)
                elif path == "/submit-delayed":
                    self._respond(
                        """<p>Submission processing</p><script>
                        setTimeout(() => document.body.insertAdjacentHTML(
                          'beforeend', '<p>Your inquiry has been received</p>'
                        ), 500);
                        </script>"""
                    )
                elif path == "/submit-uncertain":
                    self._respond("The server accepted the request for processing.")
                else:
                    self._respond("Your inquiry has been received.")

            def _respond(self, content, status=200):
                self.send_response(status)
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

    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.handler.submissions.clear()
        self.handler.submitted_fields.clear()

    def tearDown(self):
        self.temp_dir.cleanup()

    def run_site(self, path="/", *, timeout_ms=1000, report=False, zip_code="20147"):
        homepage = f"http://127.0.0.1:{self.server.server_port}{path}"
        report_path = Path(self.temp_dir.name) / "report.json" if report else None
        return run(
            homepage,
            zip_code,
            headless=True,
            state_path=Path(self.temp_dir.name) / "state.sqlite3",
            screenshots_dir=Path(self.temp_dir.name) / "screenshots",
            report_path=report_path,
            confirmation_timeout_ms=timeout_ms,
        )

    def test_discovers_delayed_inventory_content(self):
        result = self.run_site("/delayed")
        self.assertEqual(result.status, "confirmed", result.message)

    def test_auto_discovers_required_zip_without_override(self):
        result = self.run_site("/?layout=auto-zip", zip_code=None)
        self.assertEqual(result.status, "confirmed", result.message)
        self.assertEqual(result.zip_code, "20147")
        self.assertEqual(
            self.handler.submitted_fields["/submit"]["zip"],
            ["20147"],
        )

    def test_waits_for_new_inventory_when_used_inventory_is_already_visible(self):
        result = self.run_site("/delayed-with-used")
        self.assertEqual(result.status, "confirmed", result.message)

    def test_skips_unsafe_inventory_candidate_and_uses_valid_fallback(self):
        result = self.run_site("/?layout=inventory-fallback")
        self.assertEqual(result.status, "confirmed", result.message)
        self.assertIn("/new-inventory?type=new", result.inventory)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 1)

    def test_navigates_role_link_group_vehicle_card(self):
        result = self.run_site("/?layout=group")
        self.assertEqual(result.status, "confirmed", result.message)

    def test_waits_for_new_vehicle_when_used_vehicle_is_already_visible(self):
        result = self.run_site("/?layout=delayed-vehicle")
        self.assertEqual(result.status, "confirmed", result.message)

    def test_opens_and_submits_embedded_dialog_form(self):
        result = self.run_site("/?layout=dialog")
        self.assertEqual(result.status, "confirmed", result.message)

    def test_discovers_and_submits_form_inside_iframe(self):
        result = self.run_site("/?layout=iframe")
        self.assertEqual(result.status, "confirmed", result.message)
        self.assertEqual(result.form_discovery_result, "found")
        self.assertEqual(result.submission_result, "confirmed")
        self.assertEqual(self.handler.submissions.get("/submit", 0), 1)

    def test_parent_widget_receipt_does_not_confirm_iframe_submission(self):
        result = self.run_site("/?layout=iframe-parent-only-confirmation")
        self.assertEqual(result.status, "not_confirmed")
        self.assertIsNone(result.confirmation)
        self.assertEqual(self.handler.submissions.get("/submit-uncertain"), 1)

    def test_used_inventory_destination_is_rejected(self):
        result = self.run_site("/?layout=used-target")
        self.assertEqual(result.status, "blocked", result.message)
        self.assertIn("new-vehicle inventory link", result.message)

    def test_used_vehicle_detail_in_new_inventory_is_not_opened(self):
        result = self.run_site("/?layout=used-vehicle")
        self.assertEqual(result.status, "blocked")
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_used_vehicle_heading_overrides_new_query_parameter(self):
        result = self.run_site("/?layout=mislabelled-used")
        self.assertEqual(result.status, "blocked")
        self.assertIn("could not be verified as a new vehicle", result.message)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_invalid_javascript_destination_is_rejected(self):
        result = self.run_site("/unsafe")
        self.assertEqual(result.status, "blocked")
        self.assertIn("unsafe navigation target", result.message)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_candidate_without_validated_destination_is_not_activated(self):
        result = self.run_site("/unsafe-group")
        self.assertEqual(result.status, "blocked")
        self.assertIn("without a validated destination", result.message)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_required_unmapped_field_prevents_submission(self):
        result = self.run_site("/?layout=required")
        self.assertEqual(result.status, "blocked")
        self.assertIn("nothing was submitted", result.message)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_aria_required_unmapped_field_prevents_submission(self):
        result = self.run_site("/?layout=aria-required")
        self.assertEqual(result.status, "blocked")
        self.assertIn("nothing was submitted", result.message)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_vehicle_mismatched_form_is_not_selected(self):
        result = self.run_site("/?layout=unrelated")
        self.assertEqual(result.status, "blocked")
        self.assertIn("associated with the selected vehicle", result.message)
        self.assertEqual(self.handler.submissions.get("/submit", 0), 0)

    def test_failed_http_submission_is_not_confirmation(self):
        result = self.run_site("/?layout=failed", report=True)
        self.assertEqual(result.status, "not_confirmed")
        self.assertIsNone(result.confirmation)
        self.assertIn("HTTP 500", result.message)
        report = json.loads(Path(result.report).read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "UNCONFIRMED")
        self.assertIn("HTTP 500", report["failure_reason"])
        self.assertEqual(report["submission_result"], "submitted_unconfirmed")

    def test_delayed_confirmation_is_detected_and_reported(self):
        result = self.run_site(
            "/?layout=delayed",
            timeout_ms=3000,
            report=True,
        )
        self.assertEqual(result.status, "confirmed", result.message)
        self.assertGreater(result.duration_seconds, 0)
        report = json.loads(Path(result.report).read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "CONFIRMED")
        self.assertIsNone(report["failure_reason"])
        self.assertEqual(report["form_discovery_result"], "found")
        self.assertEqual(report["submission_result"], "confirmed")
        self.assertIn("duration_seconds", report)
        self.assertEqual(report["zip_code"], "20147")

    def test_uncertain_submission_is_not_retried(self):
        path = "/?layout=uncertain"
        first = self.run_site(path, timeout_ms=250)
        second = self.run_site(path, timeout_ms=250)
        self.assertEqual(first.status, "not_confirmed")
        self.assertEqual(second.status, "blocked")
        self.assertIn("prior attempt", second.message)
        self.assertEqual(self.handler.submissions.get("/submit-uncertain"), 1)

    def test_captcha_and_rate_limit_are_reported_without_retry(self):
        captcha = self.run_site("/captcha")
        limited = self.run_site("/limited")
        forbidden = self.run_site("/forbidden")
        self.assertEqual(captcha.status, "blocked")
        self.assertIn("CAPTCHA", captcha.message)
        self.assertEqual(limited.status, "blocked")
        self.assertIn("rate-limited", limited.message)
        self.assertEqual(forbidden.status, "blocked")
        self.assertIn("HTTP 403", forbidden.message)

    def test_external_submission_requires_explicit_domain_authorization(self):
        result = run(
            "https://not-authorized.invalid",
            "20147",
            headless=True,
            state_path=Path(self.temp_dir.name) / "state.sqlite3",
        )
        self.assertEqual(result.status, "blocked")
        self.assertIn("not been explicitly authorized", result.message)

    def test_failure_report_includes_screenshot_and_execution_time(self):
        result = self.run_site("/no-inventory", report=True)
        self.assertEqual(result.status, "blocked")
        self.assertTrue(result.screenshot)
        self.assertTrue(Path(result.screenshot).exists())
        self.assertTrue(Path(result.report).exists())
        self.assertGreater(result.duration_seconds, 0)


if __name__ == "__main__":
    unittest.main()
