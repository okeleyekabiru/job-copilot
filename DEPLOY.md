# Deploy to Render

Runs `search` + scoring daily (06:00 Lagos) and Gmail monitoring every 15 min, with a password-protected dashboard.
`apply` stays on your laptop (it needs a visible browser); the laptop pulls the queue from the server and reports back.

Cost: Web Service "Starter" (~$7/mo) + 1 GB disk (~$0.25/mo). Persistent disks are not available on the free tier.

## 1. Gmail token (laptop, once)
1. Google Cloud Console: create OAuth client (Desktop), enable Gmail API, save as `data/google_credentials.json`.
2. OAuth consent screen: set publishing status to **In production** (a personal unverified app is fine; you click through
   the warning). In "Testing" mode Google expires the refresh token after 7 days and the server stops seeing mail.
3. `python -m jobagent import-cv`, check `data/cv_data.json`, then `python -m jobagent mail` once to authorise.
   This creates `data/gmail_token.json`. Submit at least one application first, or the command exits before sign-in;
   alternatively run: `python -c "from jobagent.mailwatch import gmail_service; from jobagent.config import load_config; gmail_service(load_config())"`.

## 2. Create the service
1. Push this folder to a private GitHub repo. `.gitignore` already excludes data/, output/, config.yaml. Never commit secrets.
2. Render > New > Blueprint > pick the repo (reads `render.yaml`).
3. Set environment variables when prompted:
   - `ANTHROPIC_API_KEY`
   - `DASHBOARD_USER`, `DASHBOARD_PASSWORD` (choose a long password)
   - `API_TOKEN` (random: `python -c "import secrets;print(secrets.token_urlsafe(32))"`)
   - `NTFY_TOPIC` (optional; invent a long random topic, install the ntfy app, subscribe: phone push for interviews/offers)
4. Service > Environment > **Secret Files**, add four:
   - `config.yaml` (from `config.server.example.yaml`, with your search/eligibility blocks pasted in)
   - `cv_data.json` (your verified `data/cv_data.json`)
   - `google_credentials.json`
   - `gmail_token.json`
5. Deploy. Open the service URL, log in, then `POST /run/search` once (or wait for 06:00) to fill the queue.

## 3. Review in the browser
Open the service URL, click a job in the queue, generate/edit/approve (AI box included). Nothing is submitted from the server.

## 4. Laptop side
```bash
export JOBAGENT_URL=https://job-agent-xxxx.onrender.com
export API_TOKEN=<same token>
python -m jobagent pull-approved # downloads CVs/letters you approved in the web UI, prints local ids
python -m jobagent apply 7       # opens the pre-filled form; you submit; the outcome is reported to the server
```

## Notes
* Keep it at **one** gunicorn worker (render.yaml does): two would run two schedulers.
* Redeploys keep `/data` (jobs.db, Gmail token). Back it up occasionally: Render > Disks > Snapshots.
* Gmail errors show in red on the dashboard header. If the token dies, redo step 1.3 and replace the secret file.
* Your CV and Gmail metadata are processed by Anthropic's API and stored on Render; that is the privacy trade-off versus running locally.
