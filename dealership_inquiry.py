"""Submit a test inquiry to a new-vehicle listing on a dealership website."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import (
    Browser,
    Error as PlaywrightError,
    Frame,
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
AUTHORIZED_DOMAINS_ENV = "DEALERSHIP_INQUIRY_AUTHORIZED_DOMAINS"
US_STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN "
    "MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA "
    "WA WV WI WY DC PR AS GU MP VI".split()
)
BUSINESS_SCHEMA_TYPES = frozenset(
    (
        "autodealer",
        "cardealer",
        "automotivedealer",
        "automotivebusiness",
        "localbusiness",
    )
)
REPORT_STATUSES = {
    "confirmed": "CONFIRMED",
    "not_confirmed": "UNCONFIRMED",
    "blocked": "BLOCKED",
    "error": "FAILED",
}


@dataclass
class Result:
    status: str
    message: str
    homepage: str
    inventory: str | None = None
    vehicle: str | None = None
    confirmation: str | None = None
    stage: str | None = None
    duration_seconds: float = 0
    screenshot: str | None = None
    report: str | None = None
    zip_code: str | None = None
    form_discovery_result: str = "not_attempted"
    submission_result: str = "not_attempted"


@dataclass(frozen=True)
class LinkCandidate:
    href: str
    text: str
    context: str
    index: int


@dataclass(frozen=True)
class InquiryForm:
    context: Page | Frame
    locator: Locator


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
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in parsed.netloc)
    ):
        raise ValueError("Enter a valid http or https dealership homepage URL.")
    return value


def _configured_authorized_domains(
    cli_domains: list[str],
    environment_domains: str | None,
) -> set[str]:
    domains = {domain.strip() for domain in cli_domains if domain.strip()}
    for domain in (environment_domains or "").replace(",", "\n").splitlines():
        if domain.strip():
            domains.add(domain.strip())
    return domains


def _normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower()).strip()


def _visible_links(page: Page) -> list[LinkCandidate]:
    candidates = []
    links = page.locator("a[href], [role~='link'], [role='group']")
    for index in range(links.count()):
        element = links.nth(index)
        if not element.is_visible():
            continue
        classes = (element.get_attribute("class") or "").lower()
        element_id = (element.get_attribute("id") or "").lower()
        if "skip" in classes or "skip" in element_id:
            continue
        text = _normalized(element.inner_text())
        aria_label = element.get_attribute("aria-label") or ""
        if not text and not aria_label:
            continue
        context = element.evaluate(
            """el => {
              const parent = el.closest('article, li, [class*="vehicle"], [class*="inventory"], [class*="result"]')
                || el.parentElement;
              return parent ? parent.innerText.trim().slice(0, 1200) : '';
            }"""
        )
        href = element.evaluate(
            """el => {
              const onclick = el.getAttribute('onclick') || '';
              const locationMatch = onclick.match(/(?:window\\.)?location(?:\\.href)?\\s*=\\s*(['"])(.*?)\\1/)
                || onclick.match(/(?:window\\.)?location\\.assign\\(\\s*(['"])(.*?)\\1\\s*\\)/);
              const target = el.href || el.getAttribute('href') || el.getAttribute('data-href')
                || el.getAttribute('data-url') || (locationMatch && locationMatch[2]);
              return target ? new URL(target, window.location.href).href : '';
            }"""
        )
        candidates.append(
            LinkCandidate(
                href=href,
                text=text or _normalized(aria_label),
                context=_normalized(context or ""),
                index=index,
            )
        )
    return candidates


def _inventory_candidates(page: Page) -> list[LinkCandidate]:
    candidates = []
    for order, link in enumerate(_visible_links(page)):
        text = _normalized(link.text)
        context = _normalized(link.context)
        combined = f"{text} {context}"
        href = link.href.lower()
        query_type = parse_qs(urlparse(href).query).get("type", [""])[0].lower()
        has_new_evidence = (
            "new" in combined
            or re.search(r"(?:^|[/_-])new(?:[/_-]|$)", href) is not None
            or query_type == "new"
        )
        if query_type == "used" or any(
            term in f"{text} {href}" for term in ("used inventory", "used vehicles", "pre-owned")
        ):
            continue
        if "used" in context and not has_new_evidence:
            continue
        score = 0
        if any(term in text for term in INVENTORY_TERMS):
            score += 12
        if any(term in context for term in INVENTORY_TERMS):
            score += 8
        if has_new_evidence:
            score += 8
        if "inventory" in href:
            score += 3
        if any(path in href for path in ("/new/", "/new-inventory", "/new-vehicles")):
            score += 5
        if any(word in text for word in ("used", "service", "parts", "finance")):
            score -= 15
        if "used" in context:
            score -= 10
        if has_new_evidence and score > 0:
            candidates.append((score, order, link))
    candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    return [candidate for _, _, candidate in candidates]


def _inventory_link(page: Page) -> LinkCandidate | None:
    candidates = _inventory_candidates(page)
    return candidates[0] if candidates else None


def _vehicle_link(page: Page) -> tuple[LinkCandidate, bool] | None:
    candidates = []
    for link in _visible_links(page):
        text = _normalized(link.text)
        context = _normalized(link.context)
        href = link.href.lower()
        query_type = parse_qs(urlparse(href).query).get("type", [""])[0].lower()
        if query_type == "used" or (
            any(term in context for term in ("used", "pre-owned", "preowned", "certified"))
            and "new" not in context
        ):
            continue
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
        # Common vehicle listing page patterns
        if any(path in href for path in ("/vehicle/", "/vehicles/", "/car/", "/model/", "/details")):
            score += 3
        # Check for year patterns in href (e.g., /2024-model, /2026-model)
        if re.search(r"\b20\d{2}\b", href):
            score += 3
        if score > 0:
            candidates.append((score + (100 if is_detail else 0), link, is_detail))
    if not candidates:
        return None
    _, link, is_detail = max(candidates, key=lambda item: item[0])
    return link, is_detail


def _validate_destination(url: str) -> str:
    destination = urlparse(url)
    if (
        destination.scheme not in ("http", "https")
        or not destination.hostname
        or destination.username is not None
        or destination.password is not None
    ):
        raise ValueError(f"Refusing unsafe navigation target: {url}")
    return destination.hostname


def _follow_link(page: Page, link: LinkCandidate) -> str:
    current_url = page.url
    if not link.href:
        raise ValueError("Refusing to activate a candidate without a validated destination.")
    _validate_destination(link.href)
    if link.href.split("#", 1)[0] != current_url.split("#", 1)[0]:
        page.goto(link.href, wait_until="domcontentloaded", timeout=30000)
    else:
        page.locator("a[href], [role~='link'], [role='group']").nth(link.index).click()
    return page.url


def _wait_for_inventory_link(page: Page, timeout_ms: int = 8000) -> LinkCandidate | None:
    try:
        page.wait_for_function(
            """() => [...document.querySelectorAll('a[href], [role~="link"], [role="group"]')]
              .some(el => {
                if (!el.getClientRects().length) return false;
                const text = `${el.innerText || ''} ${el.getAttribute('aria-label') || ''}`.toLowerCase();
                const href = (el.href || el.getAttribute('href') || '').toLowerCase();
                const parent = el.closest('article, li, [class*="vehicle"], [class*="inventory"], [class*="result"]')
                  || el.parentElement;
                const context = (parent ? parent.innerText || '' : '').toLowerCase();
                const queryType = new URL(href || window.location.href, window.location.href)
                  .searchParams.get('type');
                const combined = `${text} ${context} ${href}`;
                const newEvidence = /new/.test(`${text} ${context}`)
                  || /(?:^|[/_-])new(?:[/_-]|$)/.test(href)
                  || (queryType || '').toLowerCase() === 'new';
                const normalizedType = (queryType || '').toLowerCase();
                return newEvidence
                  && normalizedType !== 'used'
                  && !/used inventory|used vehicles|pre-owned/.test(`${text} ${href}`)
                  && /new inventory|new vehicles|new vehicle inventory|new cars|shop new|view inventory|inventory/.test(combined);
              })""",
            timeout=timeout_ms,
        )
    except PlaywrightTimeoutError:
        return None
    return _inventory_link(page)


def _wait_for_inquiry_form(
    page: Page,
    vehicle_identity: str | None,
    timeout_ms: int = 5000,
) -> InquiryForm | None:
    deadline = time.monotonic() + timeout_ms / 1000
    ready_script = """() => [...document.querySelectorAll('form, [role="dialog"]')]
      .some(container => container.getClientRects().length
        && container.querySelector('input[type="email"], input[name*="email" i]'))"""
    while True:
        for frame in page.frames:
            if frame.is_detached():
                continue
            found = _find_inquiry_form_in_context(page, frame, vehicle_identity)
            if found is not None:
                return found
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return None
            try:
                frame.wait_for_function(ready_script, timeout=min(remaining_ms, 250))
            except PlaywrightTimeoutError:
                continue
            found = _find_inquiry_form_in_context(page, frame, vehicle_identity)
            if found is not None:
                return found
        if time.monotonic() >= deadline:
            return None


def _restriction_message(
    page: Page,
    response_statuses: list[tuple[int, str]],
    trusted_domains: set[str],
) -> str | None:
    for status, url in response_statuses:
        response_host = urlparse(url).hostname or ""
        if status == 429 and _authorized_host(response_host, trusted_domains):
            return f"The site rate-limited the request (HTTP 429 at {url}); automation stopped without retrying."
        if status == 403 and _authorized_host(response_host, trusted_domains):
            return f"The site restricted access (HTTP 403 at {url}); automation did not attempt to bypass it."
    try:
        text = _normalized(page.locator("body").inner_text(timeout=3000))
    except PlaywrightTimeoutError:
        text = ""
    if "access denied" in text or "don't have permission to access" in text:
        return "The site denied browser access; automation did not attempt to bypass the restriction."
    if any(term in text for term in CAPTCHA_TERMS) or page.locator(
        'iframe[src*="captcha" i], iframe[title*="captcha" i], [data-sitekey]'
    ).count():
        return "The page presented a CAPTCHA or human-verification challenge; automation did not bypass it."
    if "too many requests" in text or "rate limit" in text:
        return "The site reported a rate limit; automation stopped without retrying."
    return None


def _is_new_inventory_page(page: Page, candidate: LinkCandidate) -> bool:
    query = parse_qs(urlparse(page.url).query)
    if query.get("type") and query["type"][0].lower() != "new":
        return False
    if any(term in f"{candidate.text} {candidate.href}".lower() for term in ("used inventory", "pre-owned")):
        return False
    if query.get("type", [""])[0].lower() == "new":
        return True
    path = urlparse(page.url).path.lower()
    if any(term in path for term in ("/new-inventory", "/new-vehicles")):
        return True
    text = _normalized(candidate.text + " " + candidate.context)
    return "new" in text and "used" not in text


def _is_new_vehicle_page(
    page: Page,
    came_from_new_inventory: bool = False,
    candidate: LinkCandidate | None = None,
) -> bool:
    query = parse_qs(urlparse(page.url).query)
    title = _normalized(page.title())
    headings = page.locator("h1, h2, [role='heading']")
    heading_text = " ".join(
        _normalized(headings.nth(index).inner_text())
        for index in range(headings.count())
        if headings.nth(index).is_visible()
    )
    if re.search(r"\bused\b|\bpre[\s-]?owned\b", f"{title} {heading_text}"):
        return False
    if query.get("type"):
        return query["type"][0].lower() == "new"
    body_text = _normalized(page.locator("body").inner_text(timeout=3000))
    if any(term in body_text for term in ("used vehicle", "pre-owned", "preowned")):
        return False
    condition_text = " ".join((title, heading_text))
    if candidate is not None:
        condition_text += f" {candidate.text} {candidate.context}"
    condition_text += " " + " ".join(
        _normalized(value)
        for value in page.locator(
            '[itemprop="itemCondition"], [data-vehicle-condition], [data-condition]'
        ).all_text_contents()
    )
    has_new_evidence = re.search(r"\bnew\b", _normalized(condition_text)) is not None
    return has_new_evidence and (came_from_new_inventory or not query)


def _authorized_host(hostname: str, domains: set[str] | None) -> bool:
    if hostname in ("localhost", "127.0.0.1", "::1"):
        return True
    return any(
        hostname == domain or hostname.endswith(f".{domain}")
        for domain in (domains or set())
        if domain and "." in domain
    )


def _stable_vehicle_identifier(page: Page, vehicle_url: str) -> str | None:
    query = parse_qs(urlparse(vehicle_url).query)
    stable_keys = (
        "vin",
        "stock",
        "stocknumber",
        "stock_number",
        "vehicleid",
        "vehicle_id",
        "inventoryid",
        "inventory_id",
        "unit",
    )
    for key, values in query.items():
        normalized_key = key.lower()
        if normalized_key not in stable_keys:
            continue
        for value in values:
            normalized = _normalized(value)
            if normalized:
                return f"{normalized_key}:{normalized}"

    for selector, attribute in (
        ('input[name*="vin" i]', "value"),
        ('[itemprop="vehicleIdentificationNumber"]', "content"),
        ("[data-vin]", "data-vin"),
    ):
        elements = page.locator(selector)
        for index in range(elements.count()):
            element = elements.nth(index)
            value = (
                element.input_value()
                if attribute == "value"
                else element.get_attribute(attribute)
            )
            normalized = _normalized(value or "")
            if normalized:
                return f"vin:{normalized}"
    return None


def _submission_key(
    homepage: str,
    vehicle_url: str,
    vehicle_identifier: str | None = None,
) -> str:
    vehicle_key = vehicle_identifier or vehicle_url
    source = f"{urlparse(homepage).hostname}|{vehicle_key}|{LEAD['email']}".lower()
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _claim_submission(state_path: str | Path, key: str) -> bool:
    Path(state_path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(state_path, timeout=10)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY, created_at TEXT NOT NULL, outcome TEXT NOT NULL)"
        )
        connection.commit()
        cursor = connection.execute(
            "INSERT OR IGNORE INTO attempts (key, created_at, outcome) VALUES (?, ?, 'pending')",
            (key, datetime.now(timezone.utc).isoformat()),
        )
        connection.commit()
        return cursor.rowcount == 1
    finally:
        connection.close()


def _update_submission(state_path: str | Path, key: str, outcome: str) -> None:
    connection = sqlite3.connect(state_path, timeout=10)
    try:
        connection.execute("UPDATE attempts SET outcome = ? WHERE key = ?", (outcome, key))
        connection.commit()
    finally:
        connection.close()


def _log_event(stage: str, event: str, **fields: object) -> None:
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "event": event,
        **fields,
    }
    logging.getLogger("dealership_inquiry").info(json.dumps(payload, sort_keys=True))


def _log_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _report(result: Result, report_path: str | Path | None) -> Result:
    if report_path is None:
        return result
    path = Path(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    result.report = str(path.resolve())
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(_result_payload(result), indent=2), encoding="utf-8")
    temporary_path.replace(path)
    return result


def _result_payload(result: Result) -> dict[str, object]:
    payload = asdict(result)
    payload["status"] = REPORT_STATUSES[result.status]
    payload["failure_reason"] = None if result.status == "confirmed" else result.message
    return payload


def _infer_zip(page: Page) -> str | None:
    business_postal_codes: list[str] = []
    other_postal_codes: list[str] = []

    def collect_postal_codes(node: object) -> None:
        pending = [node]
        while pending:
            current = pending.pop()
            if isinstance(current, dict):
                schema_type = current.get("@type", [])
                if isinstance(schema_type, str):
                    schema_types = {schema_type.rsplit("/", 1)[-1].lower()}
                elif isinstance(schema_type, list):
                    schema_types = {
                        item.rsplit("/", 1)[-1].lower()
                        for item in schema_type
                        if isinstance(item, str)
                    }
                else:
                    schema_types = set()
                address = current.get("address")
                if schema_types & BUSINESS_SCHEMA_TYPES:
                    if isinstance(address, dict):
                        postal_code = address.get("postalCode")
                        if isinstance(postal_code, str):
                            business_postal_codes.append(postal_code)
                postal_code = current.get("postalCode")
                if isinstance(postal_code, str):
                    other_postal_codes.append(postal_code)
                pending.extend(current.values())
            elif isinstance(current, list):
                pending.extend(current)

    def normalize_zip(value: str) -> str | None:
        match = re.fullmatch(r"\s*(\d{5})(?:-\d{4})?\s*", value)
        return match.group(1) if match else None

    for raw_data in page.locator('script[type="application/ld+json"]').all_text_contents():
        try:
            data = json.loads(raw_data)
        except json.JSONDecodeError:
            continue
        collect_postal_codes(data)
    for postal_code in business_postal_codes + other_postal_codes:
        normalized_zip = normalize_zip(postal_code)
        if normalized_zip:
            return normalized_zip
    query_zip = parse_qs(urlparse(page.url).query).get("zipcode", [])
    for value in query_zip:
        normalized_zip = normalize_zip(value)
        if normalized_zip:
            return normalized_zip

    def find_address_zip(text: str) -> str | None:
        for match in re.finditer(r"\b([A-Z]{2})\s*,?\s*(\d{5})(?:-\d{4})?\b", text, re.I):
            if match.group(1).upper() in US_STATE_CODES:
                return match.group(2)
        return None

    for selector in (
        "address",
        '[itemprop="address"]',
        '[itemtype*="PostalAddress"]',
    ):
        for address_text in page.locator(selector).all_text_contents():
            zip_code = find_address_zip(address_text)
            if zip_code:
                return zip_code
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except PlaywrightTimeoutError:
        return None
    return find_address_zip(text)


def _wait_for_vehicle_link(page: Page, timeout_ms: int = 10000) -> tuple[LinkCandidate, bool] | None:
    try:
        page.wait_for_function(
            """() => [...document.querySelectorAll('a[href], [role~="link"], [role="group"]')]
              .some(el => {
                if (!el.getClientRects().length) return false;
                const text = `${el.innerText || ''} ${el.getAttribute('aria-label') || ''}`.toLowerCase();
                const href = (el.href || el.getAttribute('href') || '').toLowerCase();
                const parent = el.closest('article, li, [class*="vehicle"], [class*="inventory"], [class*="result"]')
                  || el.parentElement;
                const context = (parent ? parent.innerText || '' : '').toLowerCase();
                const queryType = new URL(href || window.location.href, window.location.href)
                  .searchParams.get('type');
                return (queryType || '').toLowerCase() !== 'used'
                  && !(/used|pre-owned|preowned|certified/.test(context) && !/new/.test(context))
                  && (/view details|vehicle details|view vehicle|see details|detali/.test(text)
                  || /\\/vehicle\\/|\\/vehicles\\/|\\/details|vin=/.test(href)
                  || (/vehicle/.test(text) && /available/.test(text)));
              })""",
            timeout=timeout_ms,
        )
    except PlaywrightTimeoutError:
        return None
    return _vehicle_link(page)


def _field_description(locator: Locator) -> str:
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
    labels = locator.evaluate(
        "element => Array.from(element.labels || []).map(label => label.innerText).join(' ')"
    )
    if labels:
        parts.append(labels)
    return _normalized(" ".join(parts))


def _vehicle_identity(page: Page) -> str | None:
    stable_identifier = _stable_vehicle_identifier(page, page.url)
    if stable_identifier:
        return stable_identifier.split(":", 1)[1]
    headings = page.locator("h1, h2, [role='heading']")
    for index in range(headings.count()):
        heading = headings.nth(index)
        if heading.is_visible():
            text = _normalized(heading.inner_text())
            if text:
                return text
    return None


def _identity_terms(value: str) -> set[str]:
    generic_terms = {
        "new",
        "used",
        "preowned",
        "vehicle",
        "vehicles",
        "details",
        "inventory",
        "inquiry",
        "request",
        "information",
        "contact",
        "for",
        "sale",
    }
    return {
        term
        for term in re.findall(r"[a-z0-9]+", _normalized(value))
        if term not in generic_terms and not re.fullmatch(r"20\d{2}", term)
    }


def _vehicle_identity_matches(
    identity: str,
    candidate_text: str,
    *,
    exact_identifier: bool,
) -> bool:
    normalized_candidate = _normalized(candidate_text)
    if exact_identifier:
        return re.search(
            rf"(?<![a-z0-9]){re.escape(_normalized(identity))}(?![a-z0-9])",
            normalized_candidate,
        ) is not None
    identity_terms = _identity_terms(identity)
    candidate_terms = _identity_terms(normalized_candidate)
    if not identity_terms:
        return _normalized(identity) in normalized_candidate
    required_matches = min(2, len(identity_terms))
    return len(identity_terms & candidate_terms) >= required_matches


def _find_inquiry_form_in_context(
    page: Page,
    context: Page | Frame,
    vehicle_identity: str | None,
) -> InquiryForm | None:
    for group in (context.get_by_role("dialog"), context.locator("form")):
        for index in range(group.count()):
            form = group.nth(index)
            if not form.is_visible():
                continue
            fields = form.locator("input, textarea, select")
            descriptions = [
                _field_description(fields.nth(field_index))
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
            belongs_to_vehicle = True
            if vehicle_identity:
                container_text = _normalized(form.inner_text())
                fields_text = " ".join(
                    f"{_field_description(fields.nth(i))} "
                    f"{_normalized(fields.nth(i).get_attribute('value') or '')}"
                    for i in range(fields.count())
                )
                vehicle_query = parse_qs(urlparse(page.url).query)
                query_vins = [value.lower() for value in vehicle_query.get("vin", [])]
                exact_identifier = bool(query_vins)
                identity = query_vins[0] if query_vins else vehicle_identity
                belongs_to_vehicle = _vehicle_identity_matches(
                    identity,
                    f"{container_text} {fields_text}",
                    exact_identifier=exact_identifier,
                )
            if has_email and has_phone and has_name and belongs_to_vehicle:
                return InquiryForm(context, form)
    return None


def _find_inquiry_form(page: Page, vehicle_identity: str | None = None) -> InquiryForm | None:
    for frame in page.frames:
        if frame.is_detached():
            continue
        found = _find_inquiry_form_in_context(page, frame, vehicle_identity)
        if found is not None:
            return found
    return None


def _fill_inquiry_form(
    page: Page,
    zip_code: str | None,
    vehicle_identity: str | None = None,
    before_submit: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    chosen = _find_inquiry_form(page, vehicle_identity)
    if chosen is None:
        return False, "No inquiry form with name, phone, and email fields was found."

    form = chosen.locator
    fields = form.locator("input, textarea, select")
    field_descriptions = [
        _field_description(fields.nth(index))
        for index in range(fields.count())
    ]
    dialogs = chosen.context.get_by_role("dialog")
    visible_dialog = next(
        (dialogs.nth(index) for index in range(dialogs.count()) if dialogs.nth(index).is_visible()),
        None,
    )
    form_text = _normalized(
        visible_dialog.inner_text() if visible_dialog is not None else form.inner_text()
    )
    page_text = _normalized(page.locator("body").inner_text())
    if chosen.context is not page:
        page_text += " " + _normalized(chosen.context.locator("body").inner_text())
    consent_text = f"{form_text} {page_text}"
    has_phone_field = any(
        any(term in description for term in ("phone", "mobile", "telephone"))
        for description in field_descriptions
    )
    if has_phone_field and "marketing" in consent_text and any(
        term in consent_text
        for term in ("calls", "text messages", "texts", "sms", "communications")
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
        description = _field_description(field)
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
            and "zip" in _field_description(field)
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
    submit = form.locator("button[type='submit'], button:not([type])").filter(has_text=submit_pattern)
    input_submit = form.locator("input[type='submit']")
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
    invalid_fields = form.locator(":invalid")
    invalid_descriptions = []
    for index in range(invalid_fields.count()):
        field = invalid_fields.nth(index)
        if field.is_visible():
            invalid_descriptions.append(_field_description(field) or "unnamed required field")
    required_fields = form.locator("[required], [aria-required='true']")
    for index in range(required_fields.count()):
        field = required_fields.nth(index)
        if not field.is_visible() or not field.is_enabled():
            continue
        kind = (field.get_attribute("type") or "").lower()
        role = (field.get_attribute("role") or "").lower()
        if kind == "radio":
            has_value = field.evaluate(
                """element => {
                  if (!element.name || !element.form) return element.checked;
                  return Array.from(element.form.elements).some(
                    candidate => candidate.type === 'radio'
                      && candidate.name === element.name
                      && candidate.checked
                  );
                }"""
            )
        elif kind == "checkbox" or role in ("checkbox", "switch"):
            has_value = (
                field.is_checked()
                if kind == "checkbox"
                else field.get_attribute("aria-checked") == "true"
            )
        elif role == "radio":
            has_value = field.get_attribute("aria-checked") == "true"
        else:
            has_value = bool(
                str(
                    field.evaluate(
                        "element => 'value' in element ? element.value : element.innerText"
                    )
                    or ""
                ).strip()
            )
        if not has_value:
            invalid_descriptions.append(
                _field_description(field) or "unnamed required field"
            )
    if invalid_descriptions:
        return (
            False,
            "Required fields are missing or invalid; nothing was submitted: "
            + ", ".join(sorted(set(invalid_descriptions))),
        )
    if before_submit is not None and not before_submit():
        return False, "A prior attempt exists for this vehicle; not submitting again."
    if submit_index is not None:
        submit.nth(submit_index).click()
    else:
        input_submit.nth(input_index).click()
    return True, "Inquiry submitted; checking the page for a receipt confirmation."


def _confirmation(
    page: Page | Frame,
    previous_text: str,
    timeout_ms: int = 10000,
) -> str | None:
    baselines = [
        _normalized(previous_text).count(phrase) for phrase in CONFIRMATION_TERMS
    ]
    deadline = time.monotonic() + timeout_ms / 1000
    receipt_script = """({phrases, counts}) => {
      const text = (document.body?.innerText || '').toLowerCase().replace(/\\s+/g, ' ').trim();
      return phrases.some((phrase, index) => {
        let count = 0;
        let from = 0;
        while ((from = text.indexOf(phrase, from)) !== -1) {
          count += 1;
          from += phrase.length;
        }
        return count > counts[index];
      });
    }"""
    while True:
        current_text = _normalized(page.locator("body").inner_text(timeout=1000))
        for phrase_index, phrase in enumerate(CONFIRMATION_TERMS):
            if current_text.count(phrase) > baselines[phrase_index]:
                return phrase
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            return None
        try:
            page.wait_for_function(
                receipt_script,
                arg={"phrases": list(CONFIRMATION_TERMS), "counts": baselines},
                timeout=min(remaining_ms, 250),
            )
        except PlaywrightTimeoutError:
            pass
        else:
            current_text = _normalized(page.locator("body").inner_text(timeout=1000))
            for phrase_index, phrase in enumerate(CONFIRMATION_TERMS):
                if current_text.count(phrase) > baselines[phrase_index]:
                    return phrase
        if time.monotonic() >= deadline:
            return None


def run(
    homepage: str,
    zip_code: str | None,
    headless: bool,
    *,
    authorized_domains: set[str] | None = None,
    report_path: str | Path | None = None,
    screenshots_dir: str | Path | None = None,
    state_path: str | Path = ".inquiry-state.sqlite3",
    browser_channel: str | None = None,
    confirmation_timeout_ms: int = 10000,
) -> Result:
    started = time.monotonic()
    stage = "validate_input"
    normalized_homepage = homepage
    inventory_url: str | None = None
    vehicle_url: str | None = None
    browser: Browser | None = None
    page: Page | None = None
    response_statuses: list[tuple[int, str]] = []
    form_discovery_result = "not_attempted"
    submission_result = "not_attempted"

    def complete(status: str, message: str, confirmation: str | None = None) -> Result:
        nonlocal browser
        screenshot_path = None
        duration = round(time.monotonic() - started, 3)
        if status != "confirmed" and page is not None and screenshots_dir is not None:
            path = Path(screenshots_dir)
            path.mkdir(parents=True, exist_ok=True)
            screenshot_file = path / f"failure-{int(time.time() * 1000)}.png"
            try:
                page.screenshot(
                    path=str(screenshot_file),
                    full_page=True,
                    timeout=10000,
                    mask=[page.locator("input, textarea")],
                )
                screenshot_path = str(screenshot_file.resolve())
            except PlaywrightError as error:
                _log_event(stage, "screenshot_failed", error=str(error))
                message = f"{message} Screenshot capture failed: {error}"
        if browser is not None:
            try:
                browser.close()
            except PlaywrightError as error:
                _log_event(stage, "browser_close_failed", error=str(error))
            browser = None
        result = Result(
            status=status,
            message=message,
            homepage=normalized_homepage,
            inventory=inventory_url,
            vehicle=vehicle_url,
            confirmation=confirmation,
            stage=stage,
            duration_seconds=duration,
            screenshot=screenshot_path,
            zip_code=zip_code,
            form_discovery_result=form_discovery_result,
            submission_result=submission_result,
        )
        try:
            result = _report(result, report_path)
        except OSError as error:
            result.status = "error"
            result.message = f"Could not write JSON report: {error}"
        _log_event(
            stage,
            "finished",
            status=result.status,
            duration_seconds=duration,
            report=result.report,
            screenshot=result.screenshot,
        )
        return result

    def advance(next_stage: str) -> None:
        nonlocal stage
        stage = next_stage
        _log_event(stage, "started")

    try:
        normalized_homepage = normalize_url(homepage)
        parsed_homepage = urlparse(normalized_homepage)
        authorized_domains = {
            domain.strip().lower().lstrip(".").removeprefix("www.")
            for domain in (authorized_domains or set())
        }
        trusted_domains = authorized_domains | {parsed_homepage.hostname or ""}
        if not _authorized_host(parsed_homepage.hostname or "", authorized_domains):
            return complete(
                "blocked",
                "This website has not been explicitly authorized for testing. Pass --authorize-domain with its approved test domain before running.",
            )
        advance("open_homepage")
        _log_event(stage, "target", hostname=parsed_homepage.hostname)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=headless, channel=browser_channel)
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.on(
                "response",
                lambda response: response_statuses.append((response.status, response.url))
                if response.status >= 400
                else None,
            )
            response = page.goto(normalized_homepage, wait_until="domcontentloaded", timeout=30000)
            if response is not None and response.status == 429:
                return complete(
                    "blocked",
                    f"The site rate-limited the request (HTTP 429 at {response.url}); automation stopped without retrying.",
                )
            restriction = _restriction_message(page, response_statuses, trusted_domains)
            if restriction:
                return complete("blocked", restriction)

            zip_code = zip_code or _infer_zip(page)
            if _wait_for_inventory_link(page) is None:
                return complete("blocked", "Could not identify a new-vehicle inventory link on the homepage.")
            inventory_link = None
            candidate_error = None
            unauthorized_candidate = False
            for candidate_link in _inventory_candidates(page):
                if not candidate_link.href:
                    candidate_error = (
                        "Refusing to activate a candidate without a validated destination."
                    )
                    continue
                try:
                    candidate_host = _validate_destination(candidate_link.href)
                except ValueError as error:
                    candidate_error = str(error)
                    continue
                if not _authorized_host(candidate_host, trusted_domains):
                    unauthorized_candidate = True
                    continue
                inventory_link = candidate_link
                break
            if inventory_link is None:
                if candidate_error:
                    return complete("blocked", candidate_error)
                if unauthorized_candidate:
                    return complete(
                        "blocked",
                        "The inventory destination is outside the explicitly authorized domain.",
                    )
                return complete(
                    "blocked",
                    "No safe, authorized new-vehicle inventory destination was found.",
                )
            try:
                inventory_url = _follow_link(page, inventory_link)
            except ValueError as error:
                return complete("blocked", str(error))
            if not _authorized_host(urlparse(inventory_url).hostname or "", trusted_domains):
                return complete(
                    "blocked",
                    "The inventory destination is outside the explicitly authorized domain.",
                )
            restriction = _restriction_message(page, response_statuses, trusted_domains)
            if restriction:
                return complete("blocked", restriction)
            if not _is_new_inventory_page(page, inventory_link):
                return complete(
                    "blocked",
                    "The selected destination could not be verified as new-vehicle inventory.",
                )
            _log_event("inventory", "validated", url=_log_url(inventory_url))
            zip_code = zip_code or _infer_zip(page)

            for _ in range(3):
                advance("find_vehicle")
                vehicle_candidate = _wait_for_vehicle_link(page)
                if vehicle_candidate is None:
                    return complete(
                        "blocked",
                        "Could not identify a vehicle listing or vehicle-details link on new inventory.",
                    )
                candidate, is_detail = vehicle_candidate
                try:
                    vehicle_host = _validate_destination(candidate.href)
                except ValueError as error:
                    return complete("blocked", str(error))
                if not _authorized_host(vehicle_host, trusted_domains):
                    return complete(
                        "blocked",
                        "The vehicle destination is outside the explicitly authorized domain.",
                    )
                try:
                    vehicle_url = _follow_link(page, candidate)
                except ValueError as error:
                    return complete("blocked", str(error))
                if not _authorized_host(urlparse(vehicle_url).hostname or "", trusted_domains):
                    return complete(
                        "blocked",
                        "The vehicle destination is outside the explicitly authorized domain.",
                    )
                restriction = _restriction_message(page, response_statuses, trusted_domains)
                if restriction:
                    return complete("blocked", restriction)
                if is_detail:
                    break
            else:
                return complete("blocked", "Could not reach an individual vehicle details page.")

            advance("validate_vehicle")
            page.wait_for_function(
                "() => Boolean(document.body && document.body.innerText.trim())",
                timeout=10000,
            )
            if not _is_new_vehicle_page(
                page,
                came_from_new_inventory=True,
                candidate=candidate,
            ):
                return complete(
                    "blocked",
                    "The selected vehicle details page could not be verified as a new vehicle.",
                )
            vehicle_url = page.url
            if not _authorized_host(urlparse(vehicle_url).hostname or "", authorized_domains):
                return complete(
                    "blocked",
                    "The selected vehicle is hosted outside the explicitly authorized domain.",
                )
            vehicle_identity = _vehicle_identity(page)
            if not vehicle_identity:
                return complete(
                    "blocked",
                    "Could not identify the selected vehicle, so its inquiry form cannot be safely matched.",
                )
            _log_event(stage, "validated", url=_log_url(vehicle_url))
            zip_code = zip_code or _infer_zip(page)

            restriction = _restriction_message(page, response_statuses, trusted_domains)
            if restriction:
                return complete("blocked", restriction)
            advance("find_inquiry_form")
            form_discovery_result = "not_found"
            chosen = _wait_for_inquiry_form(page, vehicle_identity, timeout_ms=1000)
            if chosen is None:
                cta_pattern = re.compile("|".join(re.escape(term) for term in INQUIRY_TERMS), re.I)
                for ctas in (
                    page.get_by_role("button", name=cta_pattern),
                    page.get_by_role("link", name=cta_pattern),
                ):
                    for index in range(ctas.count()):
                        if ctas.nth(index).is_visible():
                            ctas.nth(index).click()
                            chosen = _wait_for_inquiry_form(page, vehicle_identity)
                            break
                    if chosen is not None:
                        break
            if chosen is None:
                return complete(
                    "blocked",
                    "No inquiry form associated with the selected vehicle was found.",
                )

            form_discovery_result = "found"
            advance("prepare_inquiry")
            submission_result = "not_submitted"
            previous_form_text = _normalized(
                chosen.context.locator("body").inner_text(timeout=5000)
            )
            stable_vehicle_id = _stable_vehicle_identifier(page, vehicle_url)
            key = _submission_key(normalized_homepage, vehicle_url, stable_vehicle_id)
            response_count_before_submit = len(response_statuses)

            def claim_attempt() -> bool:
                nonlocal submission_result
                claimed = _claim_submission(state_path, key)
                if not claimed:
                    _log_event(stage, "duplicate_blocked", vehicle=_log_url(vehicle_url))
                    return False
                submission_result = "outcome_uncertain"
                _log_event(stage, "submission_claimed", vehicle=_log_url(vehicle_url))
                return True

            submitted, message = _fill_inquiry_form(
                page,
                zip_code,
                vehicle_identity,
                before_submit=claim_attempt,
            )
            if not submitted:
                return complete("blocked", message)

            submission_result = "submitted_unconfirmed"
            advance("verify_confirmation")
            confirmation = _confirmation(
                chosen.context,
                previous_form_text,
                timeout_ms=confirmation_timeout_ms,
            )
            if confirmation:
                _update_submission(state_path, key, "confirmed")
                submission_result = "confirmed"
                return complete(
                    "confirmed",
                    "The dealership page displayed new receipt evidence.",
                    confirmation,
                )
            _update_submission(state_path, key, "uncertain")
            server_errors = [
                f"HTTP {status} at {url}"
                for status, url in response_statuses[response_count_before_submit:]
                if status >= 500
                and _authorized_host(urlparse(url).hostname or "", trusted_domains)
            ]
            if server_errors:
                _log_event(stage, "submission_server_error", responses=server_errors)
                failure_detail = f" The site returned {server_errors[-1]}."
            else:
                failure_detail = ""
            return complete(
                "not_confirmed",
                "The form was submitted, but no new receipt confirmation appeared before the timeout."
                + failure_detail
                + " The attempt is recorded to prevent duplicate submission.",
            )
    except PlaywrightTimeoutError as error:
        return complete("blocked", f"Timed out during {stage}: {error}")
    except (ValueError, PlaywrightError, OSError, sqlite3.Error) as error:
        return complete("error", f"{stage} failed: {error}")
    finally:
        if browser is not None:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find a dealership's new-vehicle inventory, open a listing, and submit a test inquiry."
    )
    parser.add_argument("homepage", help="Dealership homepage URL")
    parser.add_argument("--zip", dest="zip_code", help="Dealership ZIP code, if the inquiry form requires it")
    parser.add_argument("--headed", action="store_true", help="Show the browser while it runs")
    parser.add_argument(
        "--channel",
        choices=("chrome", "msedge"),
        help="Use an installed Chrome or Edge browser instead of Playwright's bundled Chromium",
    )
    parser.add_argument(
        "--authorize-domain",
        action="append",
        default=[],
        metavar="DOMAIN",
        help=(
            "Explicitly authorize this test domain for submission; repeat for approved linked domains. "
            "May also be preconfigured with DEALERSHIP_INQUIRY_AUTHORIZED_DOMAINS."
        ),
    )
    parser.add_argument("--report", default="reports/latest.json", help="Path for the JSON run report")
    parser.add_argument(
        "--screenshots-dir",
        default="reports/screenshots",
        help="Directory for screenshots captured on blocked or unconfirmed runs",
    )
    parser.add_argument(
        "--state-file",
        default=".inquiry-state.sqlite3",
        help="Persistent attempt ledger used to prevent duplicate submissions",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    try:
        result = run(
            args.homepage,
            args.zip_code,
            headless=not args.headed,
            authorized_domains=_configured_authorized_domains(
                args.authorize_domain,
                os.environ.get(AUTHORIZED_DOMAINS_ENV),
            ),
            report_path=args.report,
            screenshots_dir=args.screenshots_dir,
            state_path=args.state_file,
            browser_channel=args.channel,
        )
    except (ValueError, PlaywrightError, OSError, sqlite3.Error) as error:
        result = Result("error", str(error), args.homepage, stage="startup")
    print(json.dumps(_result_payload(result), indent=2))
    return 0 if result.status == "confirmed" else 1


if __name__ == "__main__":
    sys.exit(main())
