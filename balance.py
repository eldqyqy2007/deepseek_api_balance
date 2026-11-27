#!/usr/bin/env python3
"""
deepseek-balance - print the USD credit balance of a DeepSeek API account.

The API key is prompted for on every run with hidden input and never stored.
If the account has a USD balance it is shown as-is. Otherwise the available
balance is converted to USD using a live, key-less exchange-rate API.

Usage:
    deepseek-balance          # prompts for the key, prints the USD balance
    deepseek-balance --json   # raw DeepSeek response (all currencies)
"""

import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.request

API_URL = "https://api.deepseek.com/user/balance"
TIMEOUT = 15
SEP = "-" * 40
USD = "USD"

# Free, no-key FX sources. Rates are "how many <CODE> for 1 USD".
FX_PROVIDERS = (
    ("open.er-api.com", "https://open.er-api.com/v6/latest/USD"),
    ("frankfurter.app", "https://api.frankfurter.app/latest?from=USD"),
)

HEADERS = {
    "Accept": "application/json",
    "User-Agent": "deepseek-balance/1.4",
}


class ApiError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _supports_color():
    return (
        sys.stdout.isatty()
        and os.environ.get("NO_COLOR") is None
        and os.environ.get("TERM") != "dumb"
    )


class C:
    reset = "\033[0m" if _supports_color() else ""
    green = "\033[32m" if _supports_color() else ""
    red = "\033[31m" if _supports_color() else ""
    dim = "\033[2m" if _supports_color() else ""


def ask_api_key():
    """Prompt for the key every run. Nothing is stored anywhere."""
    while True:
        try:
            key = getpass.getpass("DeepSeek API key: ")
        except (EOFError, KeyboardInterrupt):
            sys.stderr.write("\nAborted.\n")
            return None
        key = key.strip()
        if key:
            return key
        sys.stderr.write("Key cannot be empty. Try again.\n")


def http_get(url, headers=None):
    """GET a URL and return the body as text, or raise ApiError."""
    req = urllib.request.Request(url, headers=headers or HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise ApiError("HTTP %d from %s" % (e.code, url), e.code)
    except urllib.error.URLError as e:
        raise ApiError("could not reach %s - %s" % (url, e.reason))
    except TimeoutError:
        raise ApiError("request to %s timed out after %ds" % (url, TIMEOUT))


def fetch_balance(api_key):
    req = urllib.request.Request(
        API_URL,
        headers=dict(HEADERS, Authorization="Bearer " + api_key),
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace").strip()
        except Exception:
            pass
        detail = ""
        if body:
            try:
                detail = json.loads(body).get("error", {}).get("message", "")
            except Exception:
                detail = body[:200]
        msg = {
            400: "Bad request (400 Bad Request)",
            401: "Invalid API key (401 Unauthorized)",
            402: "Insufficient balance (402 Payment Required)",
            403: "Access denied (403 Forbidden)",
            404: "Endpoint not found (404 Not Found)",
            429: "Too many requests (429 Too Many Requests)",
            500: "DeepSeek server error (500 Internal Server Error)",
            503: "Service unavailable (503 Service Unavailable)",
        }.get(e.code, "Server returned HTTP %d" % e.code)
        raise ApiError(msg + (" - " + detail if detail else ""), e.code)
    except urllib.error.URLError as e:
        raise ApiError("Could not reach %s - %s" % (API_URL, e.reason))
    except TimeoutError:
        raise ApiError("Request timed out after %d seconds" % TIMEOUT)

    if not raw.strip():
        raise ApiError("Empty response from server")
    try:
        return json.loads(raw)
    except ValueError:
        raise ApiError("Response is not valid JSON: " + raw[:200])


def fetch_usd_rates(codes):
    """Return ({CODE: units_per_usd}, provider_name) for the given codes."""
    codes = sorted({c.upper() for c in codes if c})
    errors = []

    for name, url in FX_PROVIDERS:
        try:
            payload = json.loads(http_get(url))
        except (ApiError, ValueError) as e:
            errors.append("%s: %s" % (name, e))
            continue

        rates = payload.get("rates") or {}
        picked, missing = {}, []
        for code in codes:
            try:
                rate = float(rates.get(code))
            except (TypeError, ValueError):
                missing.append(code)
                continue
            if rate <= 0:
                missing.append(code)
                continue
            picked[code] = rate

        if missing:
            errors.append("%s: no rate for %s" % (name, ", ".join(missing)))
            continue

        return picked, name

    raise ApiError("Could not fetch exchange rates (" + "; ".join(errors) + ")")


def to_usd(amount, rate):
    try:
        return float(amount) / rate
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def money(value, digits=2):
    if value is None:
        return "n/a"
    try:
        return ("{:,.%df}" % digits).format(float(value))
    except (TypeError, ValueError):
        return str(value)


def build_rows(infos):
    """Return display rows. Converts to USD when no USD entry exists."""
    if not infos:
        raise ApiError("No balance info returned by the API.")

    usd_rows = [i for i in infos if str(i.get("currency") or "").upper() == USD]
    if usd_rows:
        return [{
            "currency": USD,
            "converted": False,
            "total": usd_rows[0].get("total_balance"),
            "granted": usd_rows[0].get("granted_balance"),
            "paid": usd_rows[0].get("topped_up_balance"),
        }]

    codes = [str(i.get("currency") or "").upper() for i in infos]
    codes = [c for c in codes if c]
    if not codes:
        raise ApiError("Balance entries have no currency code.")

    rates, source = fetch_usd_rates(codes)

    rows = []
    for info in infos:
        code = str(info.get("currency") or "").upper()
        if code not in rates:
            continue
        rate = rates[code]
        rows.append({
            "currency": code,
            "converted": True,
            "rate": rate,
            "source": source,
            "total": to_usd(info.get("total_balance"), rate),
            "granted": to_usd(info.get("granted_balance"), rate),
            "paid": to_usd(info.get("topped_up_balance"), rate),
            "total_orig": info.get("total_balance"),
            "granted_orig": info.get("granted_balance"),
            "paid_orig": info.get("topped_up_balance"),
        })

    if not rows:
        raise ApiError("Could not convert any balance to USD.")
    return rows


def print_report(data, rows):
    available = data.get("is_available")
    color = C.green if available else C.red

    print("DeepSeek API Balance")
    print(SEP)
    print("API available: %s%s%s" % (color, available, C.reset))

    for index, row in enumerate(rows):
        if index:
            print("-" * 20)

        if not row["converted"]:
            print("Currency: USD")
            print("Total:   %s%s%s" % (C.green, money(row["total"]), C.reset))
            print("Granted: %s" % money(row["granted"]))
            print("Paid:    %s" % money(row["paid"]))
        else:
            cur = row["currency"]
            print("Currency: %s -> USD (converted)" % cur)
            print("Total:   %s%s USD%s  (%s %s)"
                  % (C.green, money(row["total"]), C.reset,
                     money(row["total_orig"]), cur))
            print("Granted: %s USD  (%s %s)"
                  % (money(row["granted"]), money(row["granted_orig"]), cur))
            print("Paid:    %s USD  (%s %s)"
                  % (money(row["paid"]), money(row["paid_orig"]), cur))
            print("Rate:    1 USD = %s %s" % (money(row["rate"], 4), cur))
            print("Source:  %s" % row["source"])

    print(SEP)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="deepseek-balance",
        description="Print the USD credit balance of a DeepSeek API account. "
                    "The API key is requested on every run and never stored. "
                    "Non-USD balances are converted to USD automatically.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the raw DeepSeek JSON response (all currencies)",
    )
    args = parser.parse_args(argv)

    key = ask_api_key()
    if key is None:
        return 130

    try:
        data = fetch_balance(key)
    except ApiError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    try:
        rows = build_rows(data.get("balance_infos") or [])
    except ApiError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1

    print_report(data, rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
