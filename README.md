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

## Live testing

**Ourisman Fairfax Toyota** (`ourismanfairfaxtoyota.com`): blocked; no test
lead was submitted and no receipt was confirmed. The headless run received an
Access Denied page. A visible-browser attempt reached the Toyota SmartPath new
inventory, but its model and vehicle cards use dynamic accessible links. Page
inspection reached a 2026 RAV4 SE availability dialog requiring ZIP 22030.
The dialog says providing a mobile number authorizes marketing calls/texts.
The user chose not to submit, so no lead details were entered.

## Blocker and troubleshooting

The first live attempt failed at the homepage because the site denied
headless browser access. Retrying visibly reached inventory; inspection
showed that its vehicle cards were exposed through accessible roles rather
than ordinary `a[href]` links and appeared after a delay. The discovery code
now uses accessible links, waits for listings, follows dynamic model cards,
and handles inquiry dialogs. It also stops rather than submitting when a
phone field is tied to explicit marketing-call/text terms. CAPTCHA and access
denials are reported, not bypassed.

An end-to-end local dealership fixture verifies link discovery, lead values,
form submission, and receipt detection. A separate local test verifies that
the marketing-contact safeguard blocks submission.

The URL normalization behavior can be checked locally with:

```powershell
python -m unittest discover -s tests
```
