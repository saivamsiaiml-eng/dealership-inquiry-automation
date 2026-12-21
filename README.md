# Dealership inquiry automation

Python CLI built with Playwright. It discovers a dealership's new-vehicle
inventory and a vehicle details page, locates a vehicle-associated inquiry
form, and reports only a receipt message that appeared after submission.
There are no LLM/runtime AI calls.

## Installation

Requires Python 3.10+.
`requirements.txt` pins Playwright 1.66.1 and pytest 9.2.0.

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## Running

Only run a live submission against a test website you are explicitly
authorized to test, and use authorized test contact details. The supplied
prototype lead is `Test Lead`, `847-654-3210`, `test@gmail.com`. Submission is
disabled unless the homepage's domain is explicitly authorized. Preconfigure
approved bare domains once per PowerShell session, comma-separated:

```powershell
$env:DEALERSHIP_INQUIRY_AUTHORIZED_DOMAINS = "authorized-test-dealer.example,inventory-provider.example"
python dealership_inquiry.py https://authorized-test-dealer.example
```

The homepage is the only required command-line argument when it matches the
preconfigured allowlist. You can also pass `--authorize-domain DOMAIN`
(repeatable); those domains are added to the environment allowlist. Linked
subdomains are allowed. Separately hosted inventory providers must be
preauthorized as well. With no allowlist configured, external targets remain
blocked.

Automatic ZIP discovery is the default: the tool checks Schema.org JSON-LD
`postalCode`, a `zipcode` URL parameter, and visible US address text as it
visits the homepage, inventory, and vehicle pages. `--zip` is an optional
override, not required for normal execution. Use `--headed` to display the
browser. If Chrome is installed, use its channel instead of bundled Chromium:

```powershell
python dealership_inquiry.py https://authorized-test-dealer.example --headed --channel chrome
```

Each run emits JSON to stdout and structured JSON stage events to stderr.
Defaults save the final report to `reports/latest.json`, failure screenshots
to `reports/screenshots/`, and a persistent duplicate-attempt ledger to
`.inquiry-state.sqlite3`. Override them with `--report`,
`--screenshots-dir`, and `--state-file`. A submission with no verifiable
receipt is marked uncertain in the ledger and will not be automatically
retried; inspect the report and site before choosing a new state file.

CLI and JSON report statuses are `CONFIRMED`, `UNCONFIRMED`, `BLOCKED`, and
`FAILED`. Reports also include form discovery and submission outcomes, plus a
failure reason when applicable. CAPTCHA, access-denial, and rate-limit
responses are reported without bypassing or retrying. If visible page text
links the phone field with marketing calls or texts, the tool blocks
submission; it never selects or accepts consent.

## Tests

Install Chromium before running the browser-backed tests.

```powershell
python -m pytest tests/test_helpers.py -v
python -m pytest -v
```

The local integration suite uses only a loopback HTTP fixture. It covers
multiple dealership layouts, dynamic inventory, accessible role-based cards,
embedded/dialog and iframe forms, safe inventory-candidate fallback, ZIP
discovery and validation, vehicle/form matching, invalid required fields,
unsafe/used destinations, denied access, CAPTCHA, HTTP 429 and 500, delayed
receipt content, duplicate prevention, screenshots, and JSON reports. These
fixture results do not imply that a real dealership submission works.

## Test results and live-site evidence

| Target | Result |
|---|---|
| Local dealership fixtures | `python -m pytest -v`: 50 passed, 0 failed, 0 skipped on Python 3.13 with Playwright Chromium. Three subtests passed. One third-party AnyIO/pytest deprecation warning was emitted. |
| Local Chrome demo | Headed Chrome completed the loopback fixture flow and detected its receipt in 2.607 seconds. This was not a dealership submission. |
| Honda USA manufacturer homepage | One authorized visible run stopped at the homepage because the manufacturer’s “Search Inventory” control could not be validated as a dealership new-vehicle inventory destination. No vehicle or form was reached; no contact details were entered and no receipt was confirmed. This is not a dealership-site result. |
| Ourisman Fairfax Toyota | The initial headless attempt was denied. A visible-browser investigation reached Toyota SmartPath and a 2026 RAV4 SE availability dialog. The phone field was tied to marketing calls/texts, so submission stopped before a lead was sent. No receipt was confirmed. |

The live submission count is **0 confirmed**. No authorized live submission
was attempted in this audit, so the success rate is **not applicable (0/0
authorized submissions)**; the assessment target of 5/10 is unverified.

The site displayed ZIP 22030 in its Fairfax address and SmartPath URL. ZIP
20147 was used in local override tests and supplied on the one-time Honda
navigation attempt, which stopped before reaching a form; it was not
submitted. No live lead submission or receipt confirmation has been recorded.
For the latest audit, no authorized dealership URLs or authorized test-contact
use were available, so no additional live submission tests were attempted.

## Troubleshooting and limitations

- For browser-backed runs, install the browser with
  `python -m playwright install chromium`. If using `--channel chrome`, install
  Google Chrome separately. `--headed` displays the launched browser; it does
  not attach to an already-running Chrome profile.
- Headless browser access may be denied. Try a visible browser only where
  authorized. The tool will report access blocks; it does not disguise
  automation or bypass site restrictions.
- Direct candidate hosts are checked before navigation, and final hosts are
  checked afterward. A cross-domain HTTP redirect can be followed by the
  browser before the final-host check blocks the flow; do not test sites that
  redirect to domains you are not authorized to access.
- Inventory cards/forms vary. Discovery uses visible links, URL clues,
  accessible roles, and bounded DOM-condition waits, but unusual dealer
  platforms can still be reported as blocked.
- New inventory is validated from link labels, URL paths/parameters, and the
  destination. Details are required to remain in a new-inventory flow, and
  forms must match the vehicle VIN or visible model identity.
- Receipt detection requires a recognized phrase to appear after submit.
  Custom confirmation language may result in `not_confirmed`; generic
  success/thank-you URLs alone do not count. Inquiry forms are discovered
  across frames, while receipt confirmation is restricted to the document
  containing the selected form to avoid unrelated parent-page messages.
- A local iframe fixture exposed the initial failure: the form could not be
  found in the main document, and its receipt appeared only in the child
  frame. Discovery and post-submit receipt checks were extended to the
  associated frame; the loopback end-to-end test now confirms one submission
  and new receipt evidence. This verifies the code path, not a live dealer.
- Local fixtures also showed that an unsafe top-ranked inventory link blocked
  a valid authorized alternative, that a detail page reached from new inventory
  could pass without positive new-condition evidence, and that generic ZIP
  extraction could select unrelated postal codes. Candidate fallback is now
  restricted to safe authorized destinations; vehicle details need positive
  new evidence; dealer-typed JSON-LD and valid US address ZIPs are prioritized.
- VIN/stock identifiers now key duplicate prevention across tracking-URL
  changes. If a stable identifier is unavailable, the tool retains the full
  vehicle URL as its fallback key.
- Toyota's live investigation stopped because the phone number was tied to
  marketing calls/texts. The existing safeguard is the appropriate outcome;
  no consent or bypass change was made. Honda's run was on the manufacturer's
  site, and its inventory control did not provide a validated dealership
  inventory destination; no vehicle-specific URL was guessed or opened.

| Investigation | Root cause | Action and verification |
|---|---|---|
| Iframe form | Discovery and receipt checks originally covered only the main document. | Search frames and verify receipt in the selected form's own document; the local submit fixture confirms, while an unrelated parent toast remains unconfirmed. |
| Inventory fallback | The highest-ranked candidate could be unsafe when a valid authorized alternative existed. | Rank candidates, validate destination and authorization before navigation, then use a safe candidate; the local fixture reaches the valid inventory. |
| Vehicle condition / ZIP | Inventory provenance alone was accepted as condition evidence, and generic ZIP extraction could select unrelated data. | Require positive new evidence; prioritize dealer-typed JSON-LD and valid state/ZIP address pairs; local fixtures cover both. |
| Toyota / Honda | Toyota required marketing-contact consent; Honda was a manufacturer homepage without a validated dealership inventory destination. | No workaround or unapproved submission; both runs stopped before sending a lead. |

- A request with an uncertain result is not retried automatically. The local
  SQLite ledger intentionally errs on the side of avoiding duplicate leads.
- Hover-only navigation and parent-page confirmation messages from iframe
  forms are not treated as successful; runs can remain blocked or unconfirmed.
- Phone masks and dealer-specific extra fields have not been verified on an
  authorized live dealership.
- ZIP extraction handles common US five-digit addresses and JSON-LD
  `postalCode`; ambiguous or non-US formats may need `--zip`.
- The consent guard scans visible page text and can conservatively block if
  unrelated page copy mentions marketing calls or texts. It does not interpret
  consent language or accept consent.
- Some forms require additional fields, consent, CAPTCHA, login, or
  browser-specific behavior. Unmapped native or ARIA-required fields block
  submission.

## GitHub Actions

`.github/workflows/tests.yml` installs Python dependencies and Playwright
Chromium, then runs the full local test suite on Python 3.10 and 3.13 for
pushes and pull requests.
