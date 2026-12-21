import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from dealership_inquiry import LinkCandidate, _confirmation, _inventory_link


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

    def test_preexisting_receipt_text_does_not_count_as_new_confirmation(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            try:
                page.set_content("<p>Your inquiry has been received</p>")
                previous_text = page.locator("body").inner_text().lower()
                page.set_content("<p>Form submission is still processing</p>")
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


if __name__ == "__main__":
    unittest.main()
