# job-agent

Searches remote jobs open to Nigeria-based candidates, tailors your CV to each JD (without inventing anything), pre-fills the application form, and watches Gmail for replies. **You review and click Submit.**

```
search ──> eligibility ──> score ──> review queue ──> tailor CV ──> pre-fill form ──> YOU submit ──> Gmail monitor
(10+ feeds)  (rules, then LLM)  (Claude)   (top N/day)     (docx+pdf)    (Playwright)                   (classify, update status, notify)
```

## Setup (about 15 minutes)

```bash
cd job-agent
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
export ANTHROPIC_API_KEY=sk-ant-...
cp config.example.yaml config.yaml        # edit candidate details, keywords, boards
mkdir -p data && cp /path/to/your/cv.docx data/master_cv.docx
```

Gmail (read-only): in Google Cloud Console create an OAuth client (Desktop app), enable the Gmail API, download the JSON to `data/google_credentials.json`. First `mail` run opens a browser to authorise. The agent can never send, delete or modify mail.

## Review UI (recommended way to work)

```bash
python -m jobagent ui            # http://127.0.0.1:8000, local only
```
Queue -> click a job -> **Generate tailored CV** -> edit the CV and cover letter by hand, or type an instruction
("lead with payments, cut to 1.5 pages") and Claude revises it -> **Approve**. AI edits that would add a skill, number,
title or date not in your master CV are rejected; your own edits are allowed but flagged. Then run
`python -m jobagent apply <id>` to open the pre-filled form and submit it yourself.
On Render the same UI is at your service URL; after approving there, run `python -m jobagent pull-approved` on your laptop.

## Multi-user mode (Job Copilot): login, per-person data, daily search

```bash
python -m jobagent adduser kabiru --role admin --import-legacy   # prompts for a password; copies your existing config/CV/DB
python -m jobagent adduser wife --role member
python -m jobagent adduser pa --role reviewer --owner kabiru     # PA reviews/approves kabiru's CVs only
python -m jobagent serve --port 8010                             # login page, daily search at 06:00 per person's timezone
```
Point your tunnel at `127.0.0.1:8010` (ideally with Cloudflare Access or similar in front). Once any account exists, **every page needs a
login**; the old "local = no auth" shortcut is off. Each member has their own workspace under `data/workspaces/<name>/` (config, CV, DB,
output), edited in **Settings** (profile, keywords, boards, CV upload and import). Roles: *admin* manages users; *member* runs their own
search; *reviewer* can only review, edit and approve the owner's CVs (no settings, no search, no API token). One shared
`ANTHROPIC_API_KEY` pays for everyone; each person is capped at `llm.daily_call_cap` AI calls a day (default 400). The scheduler only runs
while `serve` is running. Set `JOBAGENT_HTTPS=1` when the tunnel serves HTTPS so cookies are marked Secure.

## Add a job by link or pasted text

Dashboard -> **Add a job**. Use it for roles the daily search never sees (company careers pages, Nigerian boards, LinkedIn).
Public pages are read automatically (structured `JobPosting` data when the site has it; otherwise the page's main text, with a prompt
to check it). **LinkedIn is never fetched** (its terms forbid it and it returns a login wall): paste the title, company and description and
keep the link. The job is scored against your CV and queued whatever the score, since you chose it. Fetching is locked down against
SSRF: http/https on ports 80/443 only, every hop and the connected IP must be public, so it cannot reach localhost or your LAN.

## Daily use (command line)

```bash
python -m jobagent import-cv          # once. Then OPEN data/cv_data.json and verify every bullet/number
python -m jobagent search             # crawl -> filter -> score -> prints the review queue
python -m jobagent show 42            # read a job + why it scored that way
python -m jobagent prepare 42 57      # tailor CV + cover letter (output/<job>/cv.docx|pdf, changes.json)
python -m jobagent apply 42           # browser opens, form pre-filled, you check and click Submit
python -m jobagent mail --watch       # poll Gmail every 15 min; notifies on interview/assessment/offer
python -m jobagent status             # pipeline view
```

Schedule `search` and `mail` with cron/launchd/Task Scheduler, e.g. `0 7 * * * cd ~/job-agent && .venv/bin/python -m jobagent search`.

Deploying the always-on parts to Render: see [DEPLOY.md](DEPLOY.md).

## What each stage does

| Stage | How | Notes |
|---|---|---|
| Search | Remotive, RemoteOK, Jobicy, Himalayas, WeWorkRemotely + Greenhouse/Lever/Ashby company boards | Add company slugs in `config.yaml`. Failing sources are skipped. |
| Eligibility | Rules first (country/city locks, "US only", hybrid, clearance), then a cheap LLM pass only for ambiguous ones | Conservative: a hard geographic lock always wins. Plain "Remote" from a US startup is usually ambiguous, so the LLM reads the JD. |
| Score | Claude scores 0-100 against `cv_data.json`, lists gaps/red flags/keywords | Threshold and daily cap in config. |
| Tailor | Claude rewrites headline/summary, reorders skills, selects and re-words bullets | `validate_tailored` rejects invented roles, titles, dates, numbers and skills; one repair attempt, then falls back to your master CV. |
| Fill | Reads every form field, Claude maps them from profile + CV, Playwright fills and uploads | Low-confidence answers are left blank and listed as "needs you". |
| Monitor | Gmail search, match to company, classify (ack/interview/assessment/rejection/offer), update status | Marks `ghosted` after 21 days of silence. |

## Hard limits (by design)

* Never clicks Submit while `require_review` is true. Auto-submit is intentionally not implemented in this MVP.
* Never solves CAPTCHAs, never types passwords, never creates accounts. Login-walled forms are skipped; the tailored CV is still produced.
* Does not scrape LinkedIn/Indeed (their terms forbid it and they block bots). Use their saved-job alerts to email you; the mail monitor ignores them, but you can paste URLs into `apply`.

## Limits you should know about

* Written and tested offline: eligibility rules, title filter, CV validation, docx rendering, DB, email matching, and form-filling against a local HTML form (Chromium) all pass (`pytest`). The LLM-dependent steps (import, scoring, tailoring, form mapping, email triage) and Gmail OAuth were **not** run against live APIs; expect to tune prompts on your first runs.
* ATS forms vary. Greenhouse/Lever/Ashby usually work; Workday/iCIMS/Taleo often need accounts, so expect manual handling.
* PDF export needs LibreOffice (`soffice`) on PATH; otherwise the .docx is used.
* Nigerian payroll: many "worldwide" roles still pay only via EOR or contractor agreements; the eligibility pass can't see that. Check before investing time.
