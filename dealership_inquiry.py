"""Submit a test inquiry to a new-vehicle listing on a dealership website."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, urlparse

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
DETAIL_TERMS = ("view details", "vehicle details", "view vehicle", "see details", "detali")
INQUIRY_TERMS = (
    "contact us",
    "request information",
    "request info",
    "get e-price",
    "get internet price",
    "check availability",
    "confirm availability",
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


@dataclass(frozen=True)
class LinkCandidate:
    href: str
    text: str
    context: str
    index: int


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


def _visible_links(page: Page) -> list[LinkCandidate]:
    """Get visible links with crash resilience for pages with many links."""
    candidates = []
    try:
        # get_by_role("link") already matches link group elements too
        all_links = page.get_by_role("link")
        link_count = all_links.count()
    except Exception:
        return candidates

    # Limit total links processed to avoid page crashes
    max_links = 200
    effective_count = min(link_count, max_links)

    # Process in small batches to avoid crashes on pages with hundreds of links
    batch_size = 20
    for start in range(0, effective_count, batch_size):
        end = min(start + batch_size, effective_count)
        for i in range(start, end):
            try:
                element = all_links.nth(i)
                if not element.is_visible():
                    continue

                # Filter out skip-links that break navigation
                cls_attr = element.get_attribute("class") or ""
                id_attr = element.get_attribute("id") or ""
                if "skip" in cls_attr or "skip" in id_attr:
                    continue
                # Handle element based on its properties, not just explicit role attribute
                text = _normalized(element.inner_text() or "")
                aria_label = element.get_attribute("aria-label") or ""
                if not text and not aria_label:
                    continue

                # Get context from parent element's nearby text
                context = ""
                try:
                    # Use a different eval approach that avoids quote nesting issues
                    parent_context = element.evaluate(
                        "function(el) { "
                        "const parent = el.closest('article, li, div, [class*=\"vehicle\"], [class*=\"inventory\"], [class*=\"result\"]); "
                        "return parent ? parent.innerText.trim().slice(0, 1200) : ''; }"
                    )
                    if parent_context:
                        context = _normalized(parent_context)
                except Exception:
                    pass

                href = element.get_attribute("href") or ""
                candidates.append(
                    LinkCandidate(
                        href=href,
                        text=text or aria_label,
                        context=context,
                        index=i,
                    )
                )
            except Exception:
                continue
    return candidates


def _inventory_link(page: Page) -> LinkCandidate | None:
    candidates = []
    for link in _visible_links(page):
        text = _normalized(link.text)
        context = _normalized(link.context)
        combined = f"{text} {context}"
        href = link.href.lower()
        score = 0
        # Check for inventory-related terms in text or context
        if any(term in text for term in INVENTORY_TERMS):
            score += 12
        if any(term in context for term in INVENTORY_TERMS):
            score += 8
        # Check for "new" in text or context
        if "new" in text:
            score += 5
        if "new" in context:
            score += 3
        # Check href for inventory-related patterns
        if "inventory" in href:
            score += 3
        if "cars" in href or "stock" in href or "lot" in href:
            score += 2
        # Penalize for non-inventory terms
        if any(word in text for word in ("used", "service", "parts", "finance")):
            score -= 15
        if "used" in context:
            score -= 10
        # Bonus for "new" in combined without "used"
        if "new" in combined and "used" not in combined:
            score += 2
        # Check for common dealership navigation patterns
        if any(path in href for path in ("/new/", "/inventory/", "/new-inventory", "/new-vehicles")):
            score += 5
        if score > 0:
            candidates.append((score, link))
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def _vehicle_link(page: Page) -> tuple[LinkCandidate, bool] | None:
    candidates = []
    for link in _visible_links(page):
        text = _normalized(link.text)
        context = _normalized(link.context)
        href = link.href.lower()
        score = 0
        is_detail = any(term in text for term in DETAIL_TERMS) or any(
            token in href for token in ("/vehicle/", "/vehicles/", "/details", "vin=")
        )
        if is_detail:
            score += 12
        if any(token in href for token in ("/vehicle/", "/vehicles/", "/details", "vin=")):
            score += 5
        # Year detection - look for 20xx or 21xx in text or context
        if re.search(r"\b20\d{2}\b", text) or re.search(r"\b20\d{2}\b", context):
            score += 2
        if "new" in text:
            score += 2
        if "new" in context:
            score += 1
        # Vehicle-related text patterns
        if "vehicle" in text:
            score += 3
        if "available" in text:
            score += 2
        # Penalize for non-vehicle terms
        if any(word in text for word in ("compare", "favorite", "save", "finance")):
            score -= 5
        if any(word in context for word in ("used", "pre-owned", "preowned", "certified")):
            score -= 8
        # Common vehicle listing page patterns
        if any(path in href for path in ("/vehicle/", "/vehicles/", "/car/", "/model/", "/details")):
            score += 3
        # Check for year patterns in href (e.g., /2024-model, /2026-model)
        if re.search(r"\b20\d{2}\b", href):
            score += 3
        if score >= 3:
            candidates.append((score + (100 if is_detail else 0), link, is_detail))
    if not candidates:
        return None
    _, link, is_detail = max(candidates, key=lambda item: item[0])
    return link, is_detail


def _follow_link(page: Page, link: LinkCandidate) -> str:
    current_url = page.url
    scheme = urlparse(link.href).scheme
    href = link.href.split("#", 1)[0]
    if scheme in ("http", "https") and href != current_url.split("#", 1)[0]:
        # Scroll the element into view before clicking
        try:
            page.evaluate(
                "element => { element.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'auto'}); }",
                link
            )
            page.wait_for_timeout(300)
            # Try clicking via page.evaluate to avoid Playwright viewport checks
            page.evaluate("element => element.click()", link)
            page.wait_for_timeout(500)
        except Exception:
            # Fallback: use Playwright's click with retry
            for attempt in range(3):
                try:
                    # Try to find by role="link group" first (for Toyota pattern),
                    # fall back to role="link" (standard).
                    target = page.locator(f"[role='link group']").filter(has_text=link.text).first
                    if target.count() > 0:
                        target.click()
                    else:
                        # Try standard "role=link" fallback
                        target = page.get_by_role("link").nth(link.index)
                        if target.count() > 0:
                            target.click()
                        else:
                            # Last resort: just click nth by index
                            page.get_by_role("link").nth(link.index).click()
                    page.wait_for_timeout(500)
                    break
                except Exception:
                    if attempt < 2:
                        page.wait_for_timeout(200)
                    else:
                        raise
        page.wait_for_load_state("domcontentloaded", timeout=30000)
    else:
        # Element without an href (e.g. a link group card) — click via its role
        try:
            # Try role="link group" first (for Toyota pattern),
            # fall back to role="link" (standard).
            target = page.locator(f"[role='link group']").filter(has_text=link.text).first
            if target.count() > 0:
                target.click()
            else:
                page.get_by_role("link").nth(link.index).click()
        except:
            page.get_by_role("link").nth(link.index).click()
        page.wait_for_timeout(800)
    return page.url


def _access_denied(page: Page) -> bool:
    try:
        text = _normalized(page.locator("body").inner_text(timeout=3000))
    except PlaywrightTimeoutError:
        return False
    return "access denied" in text or "don't have permission to access" in text


def _infer_zip(page: Page) -> str | None:
    query_zip = parse_qs(urlparse(page.url).query).get("zipcode", [])
    for value in query_zip:
        if re.fullmatch(r"\d{5}", value):
            return value
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except PlaywrightTimeoutError:
        return None
    match = re.search(r"\b[A-Z]{2}\s*,?\s*(\d{5})\b", text, re.I)
    return match.group(1) if match else None


def _wait_for_vehicle_link(page: Page, timeout_seconds: float = 10) -> tuple[LinkCandidate, bool] | None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        candidate = _vehicle_link(page)
        if candidate is not None:
            return candidate
        page.wait_for_timeout(500)
    return None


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
    for group in (page.get_by_role("dialog"), page.locator("form")):
        for index in range(group.count()):
            form = group.nth(index)
            fields = form.locator("input, textarea, select")
            descriptions = [
                _field_description(page, fields.nth(field_index))
                for field_index in range(fields.count())
            ]
            has_email = any("email" in value for value in descriptions)
            has_phone = any(
                any(term in value for term in ("phone", "mobile", "telephone", "tel"))
                for value in descriptions
            )
            has_name = any(
                any(term in value for term in ("first", "last", "name", "given-name", "surname"))
                for value in descriptions
            )
            if has_email and has_phone and has_name:
                return form
    return None


def _fill_inquiry_form(page: Page, zip_code: str | None) -> tuple[bool, str]:
    chosen = _find_inquiry_form(page)
    if chosen is None:
        return False, "No inquiry form with name, phone, and email fields was found."

    fields = chosen.locator("input, textarea, select")
    field_descriptions = [
        _field_description(page, fields.nth(index))
        for index in range(fields.count())
    ]
    form_text = _normalized(chosen.inner_text())
    has_phone_field = any(
        any(term in description for term in ("phone", "mobile", "telephone"))
        for description in field_descriptions
    )
    if has_phone_field and "marketing" in form_text and any(
        term in form_text for term in ("calls", "text messages", "sms")
    ):
        return (
            False,
            "The form links the phone number to marketing calls or texts; it was not submitted without explicit consent.",
        )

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
            and (
                field.get_attribute("required") is not None
                or field.get_attribute("aria-required") == "true"
            )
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
    inventory_url: str | None = None
    vehicle_url: str | None = None
    with sync_playwright() as playwright:
        browser: Browser = playwright.chromium.launch(headless=headless)
        page = browser.new_page()
        page.set_default_timeout(5000)
        try:
            page.goto(homepage, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1000)
            if _access_denied(page):
                return Result(
                    "blocked",
                    "The site denied browser access; automation did not attempt to bypass the restriction.",
                    homepage,
                )
            zip_code = zip_code or _infer_zip(page)
            inventory_link = _inventory_link(page)
            if inventory_link is None:
                return Result("blocked", "Could not identify a new-vehicle inventory link on the homepage.", homepage)

            inventory_url = _follow_link(page, inventory_link)
            page.wait_for_timeout(1000)
            if _access_denied(page):
                return Result(
                    "blocked",
                    "The inventory page denied browser access; automation did not attempt to bypass the restriction.",
                    homepage,
                    inventory_url,
                )
            zip_code = zip_code or _infer_zip(page)

            for _ in range(3):
                vehicle_link = _wait_for_vehicle_link(page)
                if vehicle_link is None:
                    return Result(
                        "blocked",
                        "Opened the inventory page but could not identify a vehicle or vehicle-details link.",
                        homepage,
                        inventory_url,
                        page.url,
                    )
                candidate, is_detail = vehicle_link
                vehicle_url = _follow_link(page, candidate)
                page.wait_for_timeout(800)
                if is_detail:
                    break
                if _access_denied(page):
                    return Result(
                        "blocked",
                        "A vehicle-listing page denied browser access; automation did not attempt to bypass the restriction.",
                        homepage,
                        inventory_url,
                        page.url,
                    )
            else:
                return Result(
                    "blocked",
                    "Could not reach an individual vehicle details page from the inventory listings.",
                    homepage,
                    inventory_url,
                    vehicle_url,
                )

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
            zip_code = zip_code or _infer_zip(page)

            if _find_inquiry_form(page) is None:
                cta_pattern = re.compile("|".join(re.escape(term) for term in INQUIRY_TERMS), re.I)
                for ctas in (
                    page.get_by_role("button", name=cta_pattern),
                    page.get_by_role("link", name=cta_pattern),
                ):
                    for index in range(ctas.count()):
                        if ctas.nth(index).is_visible():
                            ctas.nth(index).click()
                            page.wait_for_timeout(500)
                            break
                    if _find_inquiry_form(page) is not None:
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
