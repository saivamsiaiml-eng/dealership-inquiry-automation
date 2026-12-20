"""Submit a test inquiry to a new-vehicle listing on a dealership website."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from urllib.parse import urlparse

from playwright.sync_api import (
    Browser,
    Error as PlaywrightError,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)


LEAD = {
    "first_name": "Test",
    "last_name": "Lead",
    "phone": "847-654-3210",
    "email": "test@gmail.com",
}

INVENTORY_TERMS = (
    "new inventory",
    "new vehicles",
    "new vehicle inventory",
    "new cars",
    "shop new",
    "view inventory",
    "inventory",
)
DETAIL_TERMS = ("view details", "vehicle details", "view vehicle", "see details", "details")
INQUIRY_TERMS = (
    "contact us",
    "request information",
    "request info",
    "get e-price",
    "get internet price",
    "check availability",
    "ask a question",
    "send inquiry",
)
CONFIRMATION_TERMS = (
    "your inquiry has been received",
    "inquiry has been sent",
    "your message has been sent",
    "message has been received",
    "request has been submitted",
    "request has been received",
    "thank you for your inquiry",
    "thank you, your message",
    "we received your message",
)
CAPTCHA_TERMS = ("captcha", "recaptcha", "hcaptcha", "verify you are human", "robot check")


@dataclass
class Result:
    status: str
    message: str
    homepage: str
    inventory: str | None = None
    vehicle: str | None = None
    confirmation: str | None = None


def normalize_url(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("A dealership homepage URL is required.")
    if "://" not in value:
        value = f"https://{value}"
    parsed = urlparse(value)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
        or any(character.isspace() for character in parsed.netloc)
    ):
        raise ValueError("Enter a valid http or https dealership homepage URL.")
    return value


def _normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower()).strip()


def _visible_links(page: Page) -> list[dict[str, str]]:
    return page.locator("a[href]").evaluate_all(
        """links => links.filter(a => a.getClientRects().length).map(a => ({
            href: a.href,
            text: (a.innerText || a.getAttribute('aria-label') || '').trim(),
            context: (a.closest('article, li, [class*="vehicle"], [class*="inventory"], [class*="result"]')
                || a.parentElement)?.innerText?.trim().slice(0, 1200) || ''
        }))"""
    )


def _inventory_link(page: Page) -> str | None:
    candidates = []
    for link in _visible_links(page):
        text = _normalized(link["text"])
        context = _normalized(link["context"])
        combined = f"{text} {context}"
        score = 0
        if any(term in text for term in INVENTORY_TERMS):
            score += 12
        if "new" in text:
            score += 5
        if "inventory" in link["href"].lower():
            score += 3
        if any(word in text for word in ("used", "service", "parts", "finance")):
            score -= 15
        if "new" in combined and "used" not in combined:
            score += 2
        if score:
            candidates.append((score, link["href"]))
    return max(candidates, default=(0, None))[1]


def _vehicle_link(page: Page) -> str | None:
    candidates = []
    for link in _visible_links(page):
        text = _normalized(link["text"])
        context = _normalized(link["context"])
        href = link["href"].lower()
        score = 0
        if any(term in text for term in DETAIL_TERMS):
            score += 12
        if any(token in href for token in ("/vehicle/", "/vehicles/", "/details/", "/new/")):
            score += 5
        if re.search(r"\b20\d{2}\b", context):
            score += 2
        if re.search(r"\bnew\b", context):
            score += 2
        if any(word in context for word in ("used", "pre-owned", "preowned", "certified")):
            score -= 10
        if any(word in text for word in ("compare", "favorite", "save", "finance")):
            score -= 10
        if score >= 5:
            candidates.append((score, link["href"]))
    return max(candidates, default=(0, None))[1]


def _field_description(page: Page, locator: Locator) -> str:
    attributes = (
        "name",
        "id",
        "placeholder",
        "aria-label",
        "autocomplete",
        "type",
    )
    parts = []
    for attribute in attributes:
        value = locator.get_attribute(attribute)
        if value:
            parts.append(value)
    element_id = locator.get_attribute("id")
    if element_id:
        try:
            label = page.locator(f"label[for='{element_id}']").first.inner_text(timeout=300)
            parts.append(label)
        except PlaywrightTimeoutError:
            pass
    return _normalized(" ".join(parts))


def _find_inquiry_form(page: Page) -> Locator | None:
    forms = page.locator("form")
    for index in range(forms.count()):
        form = forms.nth(index)
        descriptions = [
            _field_description(page, form.locator("input, textarea").nth(field_index))
            for field_index in range(form.locator("input, textarea").count())
        ]
        has_email = any("email" in value for value in descriptions)
        has_phone = any(any(term in value for term in ("phone", "mobile", "telephone", "tel")) for value in descriptions)
        has_name = any(any(term in value for term in ("first", "last", "name", "given-name", "surname")) for value in descriptions)
        if has_email and has_phone and has_name:
            return form
    return None


def _fill_inquiry_form(page: Page, zip_code: str | None) -> tuple[bool, str]:
    chosen = _find_inquiry_form(page)
    if chosen is None:
        return False, "No inquiry form with name, phone, and email fields was found."

    fields = chosen.locator("input, textarea, select")
    found: set[str] = set()
    for index in range(fields.count()):
        field = fields.nth(index)
        if not field.is_visible() or not field.is_enabled():
            continue
        kind = (field.get_attribute("type") or "").lower()
        if kind in ("hidden", "submit", "button", "checkbox", "radio", "file"):
            continue
        description = _field_description(page, field)
        value = None
        if kind == "email" or "email" in description:
            value, key = LEAD["email"], "email"
        elif kind == "tel" or any(term in description for term in ("phone", "mobile", "telephone")):
            value, key = LEAD["phone"], "phone"
        elif any(term in description for term in ("first", "fname", "given-name")):
            value, key = LEAD["first_name"], "first"
        elif any(term in description for term in ("last", "lname", "family-name", "surname")):
            value, key = LEAD["last_name"], "last"
        elif any(term in description for term in ("zip", "postal")):
            value, key = zip_code, "zip"
        elif "name" in description and "first" not in description and "last" not in description:
            value, key = "Test Lead", "full_name"
        else:
            continue
        if value and key not in found:
            try:
                field.fill(value)
            except PlaywrightError as error:
                return False, f"Could not fill the {key} field: {error}"
            found.add(key)

    if "email" not in found or "phone" not in found or not ({"first", "full_name"} & found) or not (
        {"last", "full_name"} & found
    ):
        return False, "The form does not expose all required name, phone, and email fields."

    missing_zip = False
    for index in range(fields.count()):
        field = fields.nth(index)
        if (
            field.is_visible()
            and "zip" in _field_description(page, field)
            and field.get_attribute("required") is not None
        ):
            missing_zip = "zip" not in found
            break
    if missing_zip:
        return False, "The form requires a ZIP code; provide it with --zip."

    submit_pattern = re.compile(r"submit|send|contact|request|inquir|message|get.*price", re.I)
    submit = chosen.locator("button[type='submit'], button:not([type])").filter(has_text=submit_pattern)
    input_submit = chosen.locator("input[type='submit']")
    submit_index = next(
        (index for index in range(submit.count()) if submit.nth(index).is_visible()),
        None,
    )
    input_index = next(
        (
            index
            for index in range(input_submit.count())
            if input_submit.nth(index).is_visible()
            and submit_pattern.search(input_submit.nth(index).get_attribute("value") or "")
        ),
        None,
    )
    if submit_index is None and input_index is None:
        return False, "No recognizable inquiry submit button was found."
    if submit_index is not None:
        submit.nth(submit_index).click()
    else:
        input_submit.nth(input_index).click()
    invalid_fields = chosen.locator(":invalid")
    if any(invalid_fields.nth(index).is_visible() for index in range(invalid_fields.count())):
        return False, "The form has required fields this tool could not complete; no receipt was confirmed."
    return True, "Inquiry submitted; checking the page for a receipt confirmation."


def _confirmation(page: Page, previous_text: str, previous_url: str) -> str | None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=5000)
    except PlaywrightTimeoutError:
        pass
    try:
        page.wait_for_timeout(1200)
        current_text = _normalized(page.locator("body").inner_text(timeout=3000))
    except PlaywrightTimeoutError:
        current_text = ""
    new_text = current_text.replace(previous_text, "", 1)
    for phrase in CONFIRMATION_TERMS:
        if phrase in new_text:
            return phrase
    url = page.url.lower()
    if url != previous_url.lower() and any(term in url for term in ("thank-you", "thank_you", "confirmation", "success")):
        return f"confirmation page: {page.url}"
    return None


def run(homepage: str, zip_code: str | None, headless: bool) -> Result:
    homepage = normalize_url(homepage)
    inventory_url = None
    vehicle_url = None
    with sync_playwright() as playwright:
        browser: Browser = playwright.chromium.launch(headless=headless)
        page = browser.new_page()
        page.set_default_timeout(5000)
        try:
            page.goto(homepage, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1000)
            inventory_url = _inventory_link(page)
            if not inventory_url:
                return Result("blocked", "Could not identify a new-vehicle inventory link on the homepage.", homepage)

            page.goto(inventory_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1000)
            vehicle_url = _vehicle_link(page)
            if not vehicle_url:
                return Result(
                    "blocked",
                    "Opened the inventory page but could not identify a vehicle details link.",
                    homepage,
                    page.url,
                )

            page.goto(vehicle_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1000)
            body_text = _normalized(page.locator("body").inner_text(timeout=5000))
            if any(term in body_text for term in CAPTCHA_TERMS):
                return Result(
                    "blocked",
                    "The vehicle page presented a CAPTCHA or human-verification challenge; it was not bypassed.",
                    homepage,
                    inventory_url,
                    page.url,
                )

            if _find_inquiry_form(page) is None:
                cta_pattern = re.compile("|".join(re.escape(term) for term in INQUIRY_TERMS), re.I)
                ctas = page.locator("a, button, [role='button']").filter(has_text=cta_pattern)
                for index in range(ctas.count()):
                    if ctas.nth(index).is_visible():
                        ctas.nth(index).click()
                        page.wait_for_timeout(500)
                        break

            previous_text = _normalized(page.locator("body").inner_text(timeout=5000))
            previous_url = page.url
            filled, message = _fill_inquiry_form(page, zip_code)
            if not filled:
                return Result("blocked", message, homepage, inventory_url, vehicle_url)

            confirmation = _confirmation(page, previous_text, previous_url)
            if confirmation:
                return Result(
                    "confirmed",
                    "The dealership page displayed a receipt confirmation.",
                    homepage,
                    inventory_url,
                    vehicle_url,
                    confirmation,
                )
            return Result(
                "not_confirmed",
                "The form was submitted, but the site did not show a recognizable receipt confirmation.",
                homepage,
                inventory_url,
                vehicle_url,
            )
        except PlaywrightTimeoutError as error:
            return Result(
                "blocked",
                f"The page did not finish loading or responding: {error}",
                homepage,
                inventory_url,
                vehicle_url,
            )
        finally:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find a dealership's new-vehicle inventory, open a listing, and submit a test inquiry."
    )
    parser.add_argument("homepage", help="Dealership homepage URL")
    parser.add_argument("--zip", dest="zip_code", help="Dealership ZIP code, if the inquiry form requires it")
    parser.add_argument("--headed", action="store_true", help="Show the browser while it runs")
    args = parser.parse_args()
    try:
        result = run(args.homepage, args.zip_code, headless=not args.headed)
    except (ValueError, PlaywrightError) as error:
        result = Result("error", str(error), args.homepage)
    print(json.dumps(asdict(result), indent=2))
    return 0 if result.status == "confirmed" else 1


if __name__ == "__main__":
    sys.exit(main())
