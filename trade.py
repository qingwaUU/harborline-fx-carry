"""Operator script: place the Harborline FX Carry clips on predicted.gg.

This is the live-race half of the entry.  It is run by the operator
during the race window (never inside the grader sandbox, which has no
network and no secrets).  Python 3.13 standard library only.

Safety properties, in the order they are enforced:

1. The agent key comes from the PREDICTED_API_KEY environment variable
   or from a --secret-file JSON document (``api_key`` field) that lives
   outside this repository.  The key is never hardcoded, never printed,
   and never written to the state file or any log line.
2. Dry-run is the default.  Nothing is sent unless --execute is given.
3. Every planned clip is checked against the live instrument list
   (present, tradable, not close-only, asset_class fx) and, when the
   venue response happens to carry bid/ask fields, against a maximum
   spread.  predicted.gg normally serves no quotes, in which case the
   conservative fallback quantities from strategy.py are used.
4. Hard caps: a single clip may not exceed 1% of equity and one plan
   run may not exceed 6% of equity (the venue itself allows 25% per
   order; this strategy deliberately stays far below that).  A breach
   refuses the whole run before any order is sent.
5. Every order carries client_order_id ``mf1.<commit8>.<n>`` where
   <commit8> is the first 8 hex characters of the submitted commit and
   <n> comes from a persistent counter in the state file.  The counter
   is incremented and saved *before* each order is posted, so a crash
   or a lost response can never cause a tag to be reused.  Because the
   venue treats client_order_id as an idempotency key, re-sending the
   identical body with the same tag is safe; inventing a new tag for
   the same clip is not needed and must not be done to "retry" blindly.
   If a response is lost, look the order up by its tag first:
   GET /v1/orders?client_order_id=mf1.<commit8>.<n>

Usage (initial basket, dry-run first, then execute):

    PREDICTED_API_KEY=... python3 trade.py --commit <full-sha> --plan initial
    PREDICTED_API_KEY=... python3 trade.py --commit <full-sha> --plan initial --execute

    python3 trade.py --commit <full-sha> --plan daily --day 2 \
        --secret-file /path/outside/repo/agent-secret.json --execute

Never commit to this repository after tagged orders exist: the tag
embeds the submitted commit, and a later commit would make the tags
point at a commit that is not the submitted one.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

from strategy import check_caps, plan_legs, qty_for_target

DEFAULT_API_BASE = "https://api.predicted.gg"
DEFAULT_STATE_FILE = "~/.harborline-fx-carry-state.json"
TAG_RE = re.compile(r"^mf1\.[0-9a-f]{8}\.[1-9][0-9]*$")
COMMIT_RE = re.compile(r"^[0-9a-f]{8,40}$")


def make_tag(commit8: str, n: int) -> str:
    tag = f"mf1.{commit8}.{n}"
    if not TAG_RE.match(tag):
        raise ValueError(f"refusing to build malformed tag {tag!r}")
    return tag


class Counter:
    """Persistent monotonic order counter stored outside the repo.

    The state file records the next counter value plus a short history
    of allocated tags (symbol and side only -- never the API key).
    Allocation saves to disk before returning, so tags are never reused
    even if the process dies between allocating and posting.
    """

    def __init__(self, path: Path):
        self.path = path
        self.next_n = 1
        self.history = []
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.next_n = int(data["next_n"])
            self.history = list(data.get("history", []))
            if self.next_n < 1:
                raise ValueError(f"corrupt counter state in {path}: next_n={self.next_n}")

    def peek(self, offset: int = 0) -> int:
        return self.next_n + offset

    def allocate(self, commit8: str, symbol: str, side: str) -> str:
        n = self.next_n
        self.next_n = n + 1
        tag = make_tag(commit8, n)
        self.history.append({"n": n, "tag": tag, "symbol": symbol, "side": side})
        self._save()
        return tag

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps({"next_n": self.next_n, "history": self.history}, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)


def load_api_key(secret_file: str | None) -> str:
    """Read the agent key from the environment or a secret JSON file.

    The value is returned to the caller and used only in the
    Authorization header.  It is never printed.
    """
    key = os.environ.get("PREDICTED_API_KEY", "").strip()
    if key:
        return key
    if secret_file:
        data = json.loads(Path(secret_file).expanduser().read_text(encoding="utf-8"))
        for field in ("api_key", "agent_key", "apiKey"):
            value = str(data.get(field, "")).strip()
            if value:
                return value
        raise SystemExit(f"no api_key field found in secret file {secret_file}")
    raise SystemExit(
        "no agent key: set PREDICTED_API_KEY or pass --secret-file <path outside repo>"
    )


class Api:
    def __init__(self, base: str, api_key: str):
        self.base = base.rstrip("/")
        self._api_key = api_key

    def request(self, method: str, path: str, body: dict | None = None):
        url = self.base + path
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=payload, method=method)
        req.add_header("Authorization", f"Bearer {self._api_key}")
        req.add_header("User-Agent", "harborline-fx-carry/1.0")
        if payload is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise ApiError(exc.code, detail) from None


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def as_decimal(value, default=None):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


def fetch_fx_instruments(api: Api) -> dict:
    """All listed FX instruments by symbol, following pagination."""
    instruments = {}
    cursor = None
    while True:
        path = "/v1/instruments?asset_class=fx&limit=500"
        if cursor:
            path += f"&cursor={cursor}"
        _, page = api.request("GET", path)
        for item in page.get("items", []):
            instruments[item["symbol"]] = item
        if not page.get("has_more"):
            return instruments
        cursor = page.get("next_cursor")
        if not cursor:
            return instruments


def usd_per_unit(leg, instrument: dict):
    """USD value of one base unit if the response carries a price.

    predicted.gg serves no quote endpoint, so instrument records normally
    have no bid/ask/last fields and this returns None, selecting the
    fallback quantity.  If price fields ever appear, USD-quoted pairs
    price directly, USD-base pairs are worth one dollar per unit, and
    crosses fall back to the table rather than guessing a conversion.
    """
    price = None
    for field in ("bid", "ask", "last", "mark_price", "price", "mid"):
        price = as_decimal(instrument.get(field))
        if price is not None and price > 0:
            break
        price = None
    if price is None:
        return None
    base, _, rest = leg.symbol.partition("-")
    quote = rest.split(".")[0]
    if quote == "USD":
        return price
    if base == "USD":
        return Decimal("1")
    return None


def spread_bps(instrument: dict):
    """Bid/ask spread in basis points, or None when no quote is present."""
    bid = as_decimal(instrument.get("bid"))
    ask = as_decimal(instrument.get("ask"))
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2
    return (ask - bid) / mid * Decimal("10000")


def build_orders(legs, instruments: dict, max_spread_bps: Decimal):
    """Validate legs against the instrument list; return order dicts.

    A leg whose pair has left the list, is not tradable, is close-only,
    or shows an excessive spread is skipped with a printed reason --
    never silently replaced with a different pair.
    """
    orders = []
    for leg in legs:
        instrument = instruments.get(leg.symbol)
        if instrument is None:
            print(f"SKIP {leg.symbol}: not in the live FX instrument list")
            continue
        if instrument.get("asset_class") not in (None, "fx"):
            print(f"SKIP {leg.symbol}: asset_class is not fx")
            continue
        if not instrument.get("tradable", False):
            print(f"SKIP {leg.symbol}: not tradable now (market closed or halted)")
            continue
        if instrument.get("close_only"):
            print(f"SKIP {leg.symbol}: close-only, cannot open or add")
            continue
        spread = spread_bps(instrument)
        if spread is not None and spread > max_spread_bps:
            print(f"SKIP {leg.symbol}: spread {spread:.1f} bps over "
                  f"{max_spread_bps} bps gate")
            continue
        min_qty = as_decimal(instrument.get("min_qty"), Decimal("1"))
        increment = as_decimal(instrument.get("qty_increment"), Decimal("1"))
        qty = qty_for_target(leg, usd_per_unit(leg, instrument), min_qty, increment)
        orders.append({"leg": leg, "qty": qty, "spread_bps": spread})
    return orders


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True,
                        help="submitted commit SHA (full or at least 8 hex chars); "
                             "the first 8 go into every order tag")
    parser.add_argument("--plan", choices=("initial", "daily"), default="initial")
    parser.add_argument("--day", type=int, default=1,
                        help="daily clip number, 1-4 (only with --plan daily)")
    parser.add_argument("--execute", action="store_true",
                        help="actually place orders (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="explicit dry-run (the default); conflicts with --execute")
    parser.add_argument("--secret-file",
                        help="JSON file outside the repo holding the agent api_key")
    parser.add_argument("--state-file", default=DEFAULT_STATE_FILE,
                        help="persistent tag counter file (default outside repo)")
    parser.add_argument("--api-base", default=DEFAULT_API_BASE)
    parser.add_argument("--max-spread-bps", default="25",
                        help="skip a leg if a quoted spread exceeds this many bps")
    parser.add_argument("--allow-existing", action="store_true",
                        help="place the plan even if its pairs are already held "
                             "(required for daily clips after the initial basket)")
    args = parser.parse_args(argv)

    if args.execute and args.dry_run:
        parser.error("--execute and --dry-run conflict")
    commit = args.commit.strip().lower()
    if not COMMIT_RE.match(commit):
        parser.error("--commit must be 8-40 lowercase hex characters")
    commit8 = commit[:8]

    legs = plan_legs(args.plan, args.day)
    api = Api(args.api_base, load_api_key(args.secret_file))

    _, account = api.request("GET", "/v1/account")
    equity = as_decimal(account.get("equity"))
    if equity is None:
        raise SystemExit("account response carried no equity figure; refusing to trade")
    print(f"equity USD {equity}  plan={args.plan}"
          + (f" day={args.day}" if args.plan == "daily" else "")
          + f"  mode={'EXECUTE' if args.execute else 'DRY-RUN'}")

    # Caps are checked on the full intended plan, before any skipping,
    # so a partially skipped run can never sneak a bigger clip through.
    check_caps(legs, equity)

    # Duplicate-plan guard: if the account already holds positions in
    # this plan's pairs, a re-run would double the basket.  That is
    # still small in absolute terms, but it is not the strategy, so
    # make the operator say so explicitly with --allow-existing.
    _, positions = api.request("GET", "/v1/positions")
    held = {
        p.get("symbol")
        for p in positions.get("items", positions.get("positions", []))
        if as_decimal(p.get("qty"), Decimal("0")) != 0
    }
    overlap = sorted(held & {leg.symbol for leg in legs})
    if overlap and not args.allow_existing:
        print(f"account already holds {', '.join(overlap)}; refusing to "
              "re-place this plan without --allow-existing "
              "(daily trims after the initial basket need that flag)")
        return 5
    if overlap:
        print(f"note: already holding {', '.join(overlap)} (--allow-existing given)")

    instruments = fetch_fx_instruments(api)
    orders = build_orders(legs, instruments, Decimal(args.max_spread_bps))
    if not orders:
        print("no tradable legs in this plan right now; nothing sent")
        return 2

    counter = Counter(Path(args.state_file).expanduser())
    placed = 0
    for index, order in enumerate(orders):
        leg, qty = order["leg"], order["qty"]
        est = qty * leg.approx_usd_per_unit
        if not args.execute:
            tag = make_tag(commit8, counter.peek(index))
            print(f"DRY-RUN {tag} {leg.side} {qty} {leg.symbol} "
                  f"(est. notional USD {est:.0f})")
            continue
        tag = counter.allocate(commit8, leg.symbol, leg.side)
        body = {
            "client_order_id": tag,
            "symbol": leg.symbol,
            "asset_class": "fx",
            "side": leg.side,
            "type": "market",
            "time_in_force": "day",
            "qty": format(qty, "f"),
        }
        try:
            status, result = api.request("POST", "/v1/orders", body)
        except ApiError as exc:
            print(f"REFUSED {tag} {leg.side} {qty} {leg.symbol}: {exc}")
            if exc.status == 401:
                print("authentication failed; stopping before further orders")
                return 3
            continue
        except OSError as exc:
            # Outcome unknown: the tag is already burned in the counter.
            # Look the order up by tag before placing anything else.
            print(f"UNKNOWN {tag} {leg.symbol}: {exc}; check "
                  f"GET /v1/orders?client_order_id={tag} before retrying")
            return 4
        placed += 1
        record = result.get("order", result)
        print(f"OK {tag} {leg.side} {qty} {leg.symbol} HTTP {status} "
              f"status={record.get('status')} filled_qty={record.get('filled_qty')} "
              f"avg_fill_price={record.get('avg_fill_price')}")

    if args.execute:
        print(f"placed {placed}/{len(orders)} orders; next counter n={counter.next_n}")
    else:
        print("dry-run only; re-run with --execute to place these orders")
    return 0


if __name__ == "__main__":
    sys.exit(main())
