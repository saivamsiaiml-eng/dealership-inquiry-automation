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

Use `--headed` to watch the browser. The tool prints JSON with a `status` of
`confirmed`, `not_confirmed`, `blocked`, or `error`. A successful form click
alone is not treated as confirmation; the result must include a recognizable
receipt message or confirmation page.

## Live testing

No dealership has been live-tested yet. A homepage URL is needed to run an
end-to-end test and report the actual site response; do not treat example URLs
above as tested sites.

## Blocker and troubleshooting

No live-site blocker has been observed because a dealership homepage has not
been provided. During local testing, URL validation initially accepted a
hostname containing spaces; that failed test led to stricter validation.
Then an end-to-end local dealership fixture verified dynamic inventory and
vehicle-link discovery, lead field values, form submission, and receipt
detection. Dealerships vary in their inventory labels, form markup, and
confirmation wording; the tool reports a blocker instead of claiming success
when it cannot identify a form or receipt. CAPTCHA/human checks are reported
as blocked, not bypassed.

The URL normalization behavior can be checked locally with:

```powershell
python -m unittest discover -s tests
```
