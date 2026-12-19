# FMCSA Daily Publications Agent

Checks the FMCSA "Daily FMCSA Publications" lists every day, downloads new PDFs, and collects the email address of every carrier in the lists.

It uses the Python 3 standard library plus one package, `pypdf`, to read the PDFs.

## What it does

1. Asks the public API for the last 8 days (UTC date of the machine), ending today.
2. Compares the list with `seen.json`, the local state file.
3. Downloads each new PDF into `downloads/` right away (the download links expire in about 15 minutes).
4. Reads the USDOT number of each carrier from every PDF in `downloads/`:
   - `REGISTER`: rows of the FMCSA Daily Register tables (file name like `REGISTER20261217.pdf`)
   - `BFF`: Broker & Freight Forwarder: Financial Security Notices (file name like `BFF20261216.pdf`)
5. Looks up each USDOT number in the FMCSA Company Census File on data.transportation.gov (free, no API key) and takes the `email_address` field. If the portal answers HTTP 429 (too many requests), the agent waits and retries up to 3 times.
6. Writes all carriers to `emails.csv` with these columns: `list_type, list_date, usdot_number, legal_name, email`.
7. Prints the new items (type, date, file path) and, for each new list, every carrier with its email. If nothing is new, it prints `No new FMCSA lists.`

`seen.json` stores an item only after its PDF is downloaded. A failed download is tried again on the next run.

## About the emails

- The PDFs themselves do not contain email addresses. The email comes from FMCSA's public Company Census File.
- Some carriers have no email on file with FMCSA. They stay in `emails.csv` with an empty email field.
- New applicants can take a few days to appear in the census file. The agent tries again on each run for every carrier with no email, for all lists. When an email is found, it is added to `emails.csv` and to the Google Sheet.

## Add the data to a Google Sheet (optional)

The agent can copy all carrier rows to a Google Sheet at the end of each run.

1. Create a Google Sheet.
2. In the sheet, open Extensions → Apps Script.
3. Delete the sample code and paste the content of `google_sheet.gs`. Save.
4. Click Deploy → New deployment → gear icon → Web app.
   Set "Execute as" to **Me** and "Who has access" to **Anyone**. Deploy and allow access.
5. Copy the Web app URL.
6. Set the environment variable `GOOGLE_SHEET_WEBHOOK_URL` to that URL:
   - cron: add `GOOGLE_SHEET_WEBHOOK_URL="..."` before the command in the crontab line
   - GitHub Actions: add a repository secret named `GOOGLE_SHEET_WEBHOOK_URL`

Each run replaces the tab `FMCSA Carriers` with the full current list and rebuilds the tab `No Email` with the carriers that still have no email. When an email is found on a later run, the carrier moves out of `No Email`. If the variable is not set, the Google Sheet step is skipped. Keep the URL private: anyone with it can write to your sheet.

## Install

```bash
pip install -r requirements.txt
```

## Run once

```bash
python3 fmcsa_agent.py            # last 8 days
python3 fmcsa_agent.py --days 31  # backfill: last 31 days, in 8-day API calls
```

The agent exits with code 1 if the list cannot be fetched, a download fails, or the census lookup fails.

## Run daily with cron

Run at 13:00 UTC every day:

```cron
0 13 * * * cd /path/to/fmcsa-agent && /usr/bin/python3 fmcsa_agent.py >> fmcsa.log 2>&1
```

To update a Google Sheet from cron, add the webhook variable:

```cron
0 13 * * * cd /path/to/fmcsa-agent && GOOGLE_SHEET_WEBHOOK_URL="https://script.google.com/.../exec" /usr/bin/python3 fmcsa_agent.py >> fmcsa.log 2>&1
```

Edit the path and the Python path for your machine. Open `fmcsa.log` to see earlier reports.

## Run daily with GitHub Actions

`.github/workflows/main.yml` runs the agent with `--days 31` every day, uploads the PDFs and `emails.csv` as a workflow artifact, and commits the updated `seen.json` and `emails.csv` back to the repository.

If your default branch is protected, enable "Read and write permissions" under Settings → Actions → General → Workflow permissions.

## Files

- `fmcsa_agent.py`: the agent
- `requirements.txt`: the `pypdf` package
- `seen.json`: lists already handled, as `TYPE:YYYY-MM-DD` (created on the first run)
- `emails.csv`: all carriers and emails found (created on the first run)
- `google_sheet.gs`: the Apps Script code for the Google Sheet webhook
- `downloads/`: downloaded PDFs
- `.github/workflows/fmcsa.yml`: optional daily schedule
