# Stocks Portfolio Monitor

A small Python project that generates a portfolio monitoring digest from a local holdings file, a reusable analysis prompt, live price context from yfinance, and OpenAI web search.

The public version ships with synthetic example holdings only. Users bring their own local holdings file and API keys.

## What It Does

- Loads configured holdings from `holdings.yaml`
- Fetches latest available reference prices with yfinance
- Builds a prompt from `prompt.md`
- Uses the OpenAI API with web search to identify material portfolio developments
- Writes generated digest markdown files to `digests/`
- Optionally sends digest emails through Gmail SMTP

Generated digests, local holdings, runtime state, caches, logs, broker exports, and environment files are ignored by Git.

## Privacy And Safety

Do not commit real holdings, account values, broker exports, API keys, private strategy notes, tax records, generated digests, or sensitive financial data.

This project is for monitoring and analysis support only. It is not financial advice and does not guarantee investment outcomes.

## Setup

Install dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create your local holdings file:

```powershell
Copy-Item holdings.example.yaml holdings.yaml
```

Edit `holdings.yaml` with your own holdings and constraints. Keep it local.

Create a local `.env` file from the example:

```powershell
Copy-Item .env.example .env
```

Set at least:

```text
OPENAI_API_KEY=your_openai_api_key_here
```

Email delivery is optional. To enable it, set `SEND_MATERIAL_EMAIL=true` or `SEND_NO_CHANGE_EMAIL=true` and provide `GMAIL_USER`, `GMAIL_APP_PASSWORD`, and optionally `EMAIL_TO`.

## Run

Load your environment variables, then run:

```powershell
python run_digest.py
```

Digest files are written to `digests/`, and the last successful run timestamp is stored in `last_run.json`. Both are intentionally ignored by Git.

## Repository Notes

- `prompt.md` is a generic, reusable monitoring prompt.
- `holdings.example.yaml` contains synthetic sample data only.
- `.github/workflows/portfolio_digest.yml` validates syntax; it does not run the digest or commit generated output.
- `.gitignore` is configured to keep secrets, real portfolio data, exports, logs, caches, and generated files out of version control.
