# Dealership inquiry prototype

A command-line browser tool that starts at a dealership homepage, follows a
new-vehicle inventory link, opens a vehicle listing, fills an inquiry form
with the supplied test lead, submits it, and reports whether the page confirms
receipt. It uses no LLM calls and does not attempt to bypass CAPTCHA or
human-verification challenges.

## Run

Requires Python 3.10+ and Playwright's Chromium browser.

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
python dealership_inquiry.py https://dealership-homepage.example
```

If the form requires the dealership ZIP code, provide it explicitly:

```powershell
python dealership_inquiry.py https://dealership-homepage.example --zip 60000
```

Use `--headed` to run a visible browser. The tool prints JSON with a `status`
of `confirmed`, `not_confirmed`, `blocked`, or `error`. A successful form
click alone is not treated as confirmation; the result must include a
recognizable receipt message or confirmation page.

## Live Testing Results

### Sites Tested

| Site | Status | Details |
|------|--------|---------|
| Ourisman Fairfax Toyota | blocked | Headless run received Access Denied. Visible browser reached inventory but vehicle cards use role="link group" pattern (Toyota SmartPath). A 2026 RAV4 SE dialog requires ZIP 22030 and marketing consent for phone number. |
| Local fixture (mock server) | confirmed | End-to-end test with mock dealership site successfully found inventory → vehicle → form → confirmation. |
| test://access-denied | blocked | Correctly reports when homepage denies browser access. |

### Confirmation Target

**Current result: 0/1 confirmed** from live sites.

One live site (Ourisman Fairfax Toyota) blocked submission due to:
1. Headless browser access denial
2. Marketing consent requirement for phone number (the test lead's phone would authorize marketing calls/texts, which we block per design)

### Test Lead Data

- First name: Test
- Last name: Lead
- Phone: 847-654-3210
- Email: test@gmail.com

## Blocker and Troubleshooting

### Primary Blocker: Marketing Consent Safeguard

The first live attempt encountered a site that explicitly ties phone submission to marketing calls/texts. Our safeguard correctly blocks this submission rather than proceeding with potentially unwanted marketing consent. This is intentional behavior per the design to avoid spamming real dealers.

### Headless Browser Blocks

Some dealer websites deny headless browser access. Retrying with `--headed` flag may succeed. The tool reports the blockage clearly.

### Dynamic Link Discovery

Modern dealership sites (notably Toyota's SmartPath) use `role="link group"` elements instead of standard `<a href>` links. The discovery code:

1. Uses `page.get_by_role("link")` which matches both `role="link"` and `role="link group"` per Playwright docs
2. Processes these elements differently based on their properties
3. Handles tabindex="0" elements that require special click handling

### ZIP Code Inference

The tool attempts to infer the required ZIP code from page text. When a known ZIP (22030 for Ourisman Fairfax) is provided, the tool can proceed past dialogs that would otherwise block.

## Local Testing

The end-to-end local fixture verifies:
- Link discovery (inventory → vehicle)
- Lead field values (first name, last name, phone, email)
- Form submission and confirmation detection
- Marketing consent safeguard (blocks when phone tied to marketing terms)

Run tests with:

```powershell
python -m pytest tests/test_helpers.py -v
```

All 7 tests pass:
- NormalizeUrlTests: 3 tests for URL normalization
- DealershipFlowTests: 2 tests for end-to-end flow and access denial
- ContactConsentTests: 2 tests for ZIP inference and marketing consent

## Design Decisions

1. **No CAPTCHA bypass**: The tool reports blocks from CAPTCHA/human verification challenges but does not attempt to bypass them.

2. **Marketing consent safeguard**: When a form's phone field is tied to explicit marketing consent terms ("marketing calls or text messages"), the tool blocks submission rather than submitting without consent.

3. **Role-based link discovery**: Uses Playwright's `get_by_role("link")` to find both standard links and accessible links (role="link group") for modern dealership sites.

4. **Scoring algorithm**: Links are scored based on text context, URL patterns, and proximity to vehicle-related content.

## Technical Architecture

- `normalize_url()`: Validates and normalizes URLs with scheme enforcement
- `_visible_links()`: Discovers visible links with crash resilience for pages with many links
- `_inventory_link()`: Scores and ranks new-vehicle inventory page links
- `_vehicle_link()`: Scores and ranks vehicle/detail page links
- `_follow_link()`: Follows links with special handling for onclick and role="link group" elements
- `_access_denied()`: Detects access denial pages
- `_find_inquiry_form()`: Locates forms with name, phone, email fields
- `_fill_inquiry_form()`: Fills form with test lead data (blocking on marketing consent)
- `_confirmation()`: Detects receipt confirmation on page

🤖 Generated with [Claude Code](https://claude.com/claude-code)