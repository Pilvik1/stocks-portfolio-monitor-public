import json
import os
import ssl
import smtplib
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import yaml
import yfinance as yf
import yfinance.cache as yf_cache
from openai import OpenAI


ROOT = Path(__file__).resolve().parent
DIGESTS_DIR = ROOT / "digests"
DIGESTS_DIR.mkdir(exist_ok=True)
CACHE_DIR = ROOT / ".cache" / "yfinance"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

LAST_RUN_FILE = ROOT / "last_run.json"
HOLDINGS_FILE = ROOT / "holdings.yaml"
PROMPT_FILE = ROOT / "prompt.md"

yf_cache.set_cache_location(str(CACHE_DIR))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(
            f"Missing local holdings file: {path.name}. "
            "Copy holdings.example.yaml to holdings.yaml and add your own local configuration."
        )

    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load_last_run() -> str:
    if not LAST_RUN_FILE.exists():
        return (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0).isoformat()

    try:
        data = json.loads(LAST_RUN_FILE.read_text(encoding="utf-8"))
        value = data.get("last_successful_run_utc")
        if value:
            return value
    except Exception:
        pass

    return (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0).isoformat()


def save_last_run(ts: str) -> None:
    LAST_RUN_FILE.write_text(
        json.dumps({"last_successful_run_utc": ts}, indent=2),
        encoding="utf-8",
    )


def dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        output.append(value)
    return output


def build_price_symbol_candidates(holding: dict[str, Any]) -> list[str]:
    explicit_symbol = str(holding.get("price_symbol", "")).strip()
    if explicit_symbol:
        return [explicit_symbol]

    ticker = str(holding.get("ticker", "")).strip()
    if not ticker:
        return []

    candidates = [ticker]
    if "." not in ticker:
        candidates.append(f"{ticker}.OL")
    return dedupe_preserve_order(candidates)


def fetch_price_for_holding(holding: dict[str, Any]) -> dict[str, Any]:
    snapshot = {
        "ticker": holding.get("ticker"),
        "name": holding.get("name") or holding.get("ticker") or "Unknown holding",
        "price_symbol": None,
        "price": None,
        "currency": None,
        "as_of": None,
        "status": "unavailable",
    }

    for symbol in build_price_symbol_candidates(holding):
        snapshot["price_symbol"] = symbol
        try:
            history = yf.Ticker(symbol).history(period="5d", interval="1d", auto_adjust=False)
            closes = history.get("Close")
            if closes is None:
                continue

            closes = closes.dropna()
            if closes.empty:
                continue

            latest_index = closes.index[-1]
            latest_price = float(closes.iloc[-1])
            currency = None
            try:
                currency = yf.Ticker(symbol).fast_info.get("currency")
            except Exception:
                currency = None

            snapshot.update(
                {
                    "price_symbol": symbol,
                    "price": latest_price,
                    "currency": currency or holding.get("currency") or "N/A",
                    "as_of": latest_index.isoformat() if hasattr(latest_index, "isoformat") else str(latest_index),
                    "status": "ok",
                }
            )
            print(
                f"[price] {snapshot['name']}: {snapshot['currency']} {latest_price:.2f} "
                f"via {symbol} ({snapshot['as_of']})"
            )
            return snapshot
        except Exception:
            print(f"[price] Failed for {snapshot['name']} using {symbol}.")

    print(f"[price] Price unavailable for {snapshot['name']}")
    return snapshot


def fetch_portfolio_prices(holdings: dict[str, Any]) -> list[dict[str, Any]]:
    portfolio = holdings.get("portfolio", [])
    return [fetch_price_for_holding(holding) for holding in portfolio]


def format_price_line(snapshot: dict[str, Any], include_metadata: bool = False) -> str:
    if snapshot["status"] != "ok" or snapshot["price"] is None:
        line = f"- {snapshot['name']}: price unavailable"
    else:
        line = f"- {snapshot['name']}: {snapshot['currency']} {snapshot['price']:.2f}"

    if include_metadata and snapshot.get("price_symbol"):
        suffix = f" (symbol: {snapshot['price_symbol']}"
        if snapshot.get("as_of"):
            suffix += f", latest available: {snapshot['as_of']}"
        suffix += ")"
        line += suffix

    return line


def format_prices_section(price_snapshots: list[dict[str, Any]]) -> str:
    lines = ["Prices:"]
    lines.extend(format_price_line(snapshot) for snapshot in price_snapshots)
    return "\n".join(lines)


def build_price_context(price_snapshots: list[dict[str, Any]]) -> str:
    lines = [
        "Latest fetched prices for reference context only:",
        "These prices are supporting context, not standalone material signals.",
        "Do not treat a price move alone as material unless it is tied to thesis, valuation anchors, or a primary-source event.",
    ]
    lines.extend(format_price_line(snapshot, include_metadata=True) for snapshot in price_snapshots)
    return "\n".join(lines)


def build_input(
    prompt_template: str,
    holdings: dict,
    last_run_utc: str,
    now_utc: str,
    price_snapshots: list[dict[str, Any]],
) -> str:
    prompt = prompt_template.replace("LAST_RUN_UTC", last_run_utc)

    clean_holdings = deepcopy(holdings)
    allowed_domains = clean_holdings.pop("allowed_domains", [])
    price_context = build_price_context(price_snapshots)

    return f"""
{prompt}

Current UTC time: {now_utc}
Use only information published since: {last_run_utc}

{price_context}

Allowed source domains (prefer these strongly):
{yaml.safe_dump(allowed_domains, sort_keys=False, allow_unicode=True)}

Portfolio:
{yaml.safe_dump(clean_holdings, sort_keys=False, allow_unicode=True)}
""".strip()


def create_digest(input_text: str, allowed_domains: list[str]) -> str:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("Missing required environment variable: OPENAI_API_KEY")

    client = OpenAI(api_key=api_key)
    web_search_tool: dict[str, Any] = {"type": "web_search"}
    if allowed_domains:
        web_search_tool["filters"] = {"allowed_domains": allowed_domains}

    response = client.responses.create(
        model=os.getenv("OPENAI_MODEL", "gpt-5.4"),
        reasoning={"effort": "low"},
        tools=[web_search_tool],
        tool_choice="auto",
        include=["web_search_call.action.sources"],
        input=input_text,
    )

    return response.output_text.strip()


def parse_result(output_text: str) -> tuple[str, str]:
    lines = output_text.splitlines()
    if not lines:
        raise ValueError("Model returned empty output.")

    first_line = lines[0].strip()

    if first_line not in {"RESULT: MATERIAL", "RESULT: NO_MATERIAL_CHANGE"}:
        raise ValueError(f"Unexpected first line from model: {first_line}")

    body = "\n".join(lines[1:]).strip()

    if first_line == "RESULT: NO_MATERIAL_CHANGE":
        non_empty_lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not non_empty_lines:
            raise ValueError("Unexpected no-change body from model: missing required first line.")
        if non_empty_lines[0] != "No material portfolio change today.":
            raise ValueError(
                "Unexpected no-change body from model. Expected first non-empty line exactly: "
                "'No material portfolio change today.'"
            )

    return first_line, body


def compose_digest_body(result: str, body: str, price_section: str) -> str:
    if result == "RESULT: NO_MATERIAL_CHANGE":
        first_line = "No material portfolio change today."
        remainder = body[len(first_line):].strip() if body.startswith(first_line) else body.strip()
        sections = [first_line, price_section]
        if remainder:
            sections.append(remainder)
        return "\n\n".join(sections)

    sections = [price_section]
    if body:
        sections.append(body)
    return "\n\n".join(sections)


def write_digest_file(date_str: str, subject: str, body: str) -> Path:
    out = DIGESTS_DIR / f"{date_str}.md"
    content = f"# {subject}\n\n{body}\n"
    out.write_text(content, encoding="utf-8")
    return out


def send_email(subject: str, body: str) -> None:
    gmail_user = os.environ.get("GMAIL_USER")
    gmail_password = os.environ.get("GMAIL_APP_PASSWORD")
    if not gmail_user or not gmail_password:
        raise RuntimeError(
            "Email sending is enabled, but GMAIL_USER or GMAIL_APP_PASSWORD is missing."
        )

    email_to = os.environ.get("EMAIL_TO") or gmail_user

    msg = EmailMessage()
    msg["From"] = gmail_user
    msg["To"] = email_to
    msg["Subject"] = subject
    msg.set_content(body)

    context = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as server:
        server.login(gmail_user, gmail_password)
        server.send_message(msg)


def main() -> None:
    now_utc = utc_now_iso()
    today = datetime.now(timezone.utc).date().isoformat()

    holdings = load_yaml(HOLDINGS_FILE)
    prompt_template = load_text(PROMPT_FILE)
    last_run_utc = load_last_run()
    allowed_domains = holdings.get("allowed_domains", [])
    price_snapshots = fetch_portfolio_prices(holdings)

    input_text = build_input(prompt_template, holdings, last_run_utc, now_utc, price_snapshots)
    output_text = create_digest(input_text, allowed_domains)
    result, body = parse_result(output_text)
    final_body = compose_digest_body(result, body, format_prices_section(price_snapshots))

    send_material_email = os.getenv("SEND_MATERIAL_EMAIL", "false").lower() == "true"
    send_no_change = os.getenv("SEND_NO_CHANGE_EMAIL", "false").lower() == "true"

    if result == "RESULT: NO_MATERIAL_CHANGE":
        subject = f"Portfolio digest: no material change ({today})"
        write_digest_file(today, subject, final_body)

        if send_no_change:
            send_email(subject, final_body)

    else:
        subject = f"Portfolio digest: material update ({today})"
        write_digest_file(today, subject, final_body)
        if send_material_email:
            send_email(subject, final_body)

    save_last_run(now_utc)


if __name__ == "__main__":
    main()
