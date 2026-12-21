import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from dealership_inquiry import (
    LinkCandidate,
    _confirmation,
    _inventory_link,
    _is_new_vehicle_page,
    _stable_vehicle_identifier,
    _submission_key,
    _find_inquiry_form,
)


class ReportedBugRegressionTests(unittest.TestCase):
    def test_used_inventory_only_is_not_a_positive_candidate(self):
        used_inventory = LinkCandidate(
            href="https://dealer.example/used-inventory",
            text="Used Inventory",
            context="Used vehicles",
            index=0,
        )
        with patch("dealership_inquiry._visible_links", return_value=[used_inventory]):
            self.assertIsNone(_inventory_link(None))

    def test_negative_inventory_candidate_score_is_rejected(self):
        low_score_candidate = LinkCandidate(
            href="https://dealer.example/new/",
            text="Service",
            context="Used vehicle specials",
            index=0,
        )
        with patch("dealership_inquiry._visible_links", return_value=[low_score_candidate]):
            self.assertIsNone(_inventory_link(None))

    def test_used_vehicle_heading_overrides_new_inventory_source(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content("<h1>Used 2024 Model A</h1>")
                self.assertFalse(_is_new_vehicle_page(page, came_from_new_inventory=True))
            finally:
                browser.close()

    def test_vehicle_page_requires_positive_new_condition_evidence(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content("<title>2026 Model A</title><h1>2026 Model A</h1>")
                self.assertFalse(_is_new_vehicle_page(page, came_from_new_inventory=True))
            finally:
                browser.close()

    def test_vehicle_identity_matches_model_context_but_not_another_model(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <h1>2026 Toyota Camry LE</h1>
                    <form><p>Request information for Toyota Camry</p>
                      <input name="firstName"><input name="lastName">
                      <input name="phone"><input name="email" type="email">
                    </form>
                    """
                )
                self.assertIsNotNone(_find_inquiry_form(page, "2026 Toyota Camry LE"))
                self.assertIsNone(_find_inquiry_form(page, "2026 Toyota Corolla"))
            finally:
                browser.close()

    def test_duplicate_key_uses_stable_vin_across_tracking_url_changes(self):
        first = _submission_key(
            "https://dealer.example",
            "https://dealer.example/vehicle/123?vin=VIN-A&utm_source=one",
            "vin:VIN-A",
        )
        second = _submission_key(
            "https://dealer.example",
            "https://dealer.example/vehicle/123?vin=VIN-A&utm_source=two",
            "vin:VIN-A",
        )
        another_vehicle = _submission_key(
            "https://dealer.example",
            "https://dealer.example/vehicle/123?vin=VIN-B&utm_source=one",
            "vin:VIN-B",
        )

        self.assertEqual(first, second)
        self.assertNotEqual(first, another_vehicle)

    def test_extracts_stable_vehicle_identifier_from_vin_query(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content("<input name='vin' value='VIN-DOM'>")
                self.assertEqual(
                    _stable_vehicle_identifier(
                        page,
                        "https://dealer.example/vehicle?VIN=VIN-A&utm_source=campaign",
                    ),
                    "vin:vin-a",
                )
            finally:
                browser.close()

    def test_generic_success_url_is_not_receipt_evidence(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.route(
                    "https://dealer.example/**",
                    lambda route: route.fulfill(body="<p>Form is ready</p>"),
                )
                page.goto("https://dealer.example/success")
                previous_text = page.locator("body").inner_text().lower()
                confirmed = _confirmation(page, previous_text)
                self.assertIsNone(confirmed)
            finally:
                browser.close()

    def test_preexisting_receipt_text_remaining_on_page_is_not_new_confirmation(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content("<p>Your inquiry has been received</p>")
                previous_text = page.locator("body").inner_text().lower()
                self.assertIsNone(_confirmation(page, previous_text, timeout_ms=100))
            finally:
                browser.close()

    def test_delayed_receipt_message_is_detected(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """
                    <p>Inquiry sent</p>
                    <script>
                      setTimeout(() => {
                        document.body.insertAdjacentHTML(
                          'beforeend', '<p>Your inquiry has been received</p>'
                        );
                      }, 1800);
                    </script>
                    """
                )
                previous_text = page.locator("body").inner_text().lower()
                confirmed = _confirmation(page, previous_text)
                self.assertEqual(confirmed, "your inquiry has been received")
            finally:
                browser.close()

    def test_receipt_in_unrelated_parent_does_not_confirm_iframe_form(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content(
                    """<iframe srcdoc="<p>Vehicle inquiry form</p>"></iframe>
                    <script>
                      setTimeout(() => {
                        document.body.insertAdjacentHTML(
                          'beforeend', '<p>Your inquiry has been received</p>'
                        );
                      }, 50);
                    </script>"""
                )
                target_frame = page.frames[1]
                previous_text = target_frame.locator("body").inner_text()
                self.assertIsNone(_confirmation(target_frame, previous_text, timeout_ms=200))
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
