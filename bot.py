"""
PolySimulator BTC Daily Up/Down bot (paper trading).
Rule: when the Up or Down price of the BTC daily market reaches THRESHOLD (default 0.90),
buy that side with TRADE_USD (default $100). One trade per market. Runs 24/7.
"""
import json
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from polysim_sdk import PolySimClient, retry_on_market_warmup  # noqa: E402
from polysim_sdk.exceptions import PolySimError, RateLimitError  # noqa: E402

THRESHOLD = float(os.getenv("THRESHOLD", "0.90"))
TRADE_USD = os.getenv("TRADE_USD", "100")
MAX_PRICE = os.getenv("MAX_PRICE", "0.97")  # worst price you accept on fill
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "5"))
STATE_FILE = Path(os.getenv("STATE_FILE", "state.json"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler("bot.log")],
)
log = logging.getLogger("bot")


def load_state():
    try:
        return set(json.loads(STATE_FILE.read_text()))
    except Exception:
        return set()


def save_state(done):
    STATE_FILE.write_text(json.dumps(sorted(done)))


def parse(v):
    return json.loads(v) if isinstance(v, str) else (v or [])


def get_prices(window):
    """Return {'up': float, 'down': float} for a window, or {}."""
    try:
        nested = window["markets"][0]
        outcomes = parse(nested["outcomes"])
        prices = parse(nested["outcome_prices"])
        return {str(o).lower(): float(p) for o, p in zip(outcomes, prices)}
    except Exception as e:
        log.warning("could not read prices: %s", e)
        return {}


def main():
    if not os.getenv("POLYSIM_API_KEY"):
        sys.exit("POLYSIM_API_KEY missing. Put it in the .env file.")

    done = load_state()
    log.info("Started. threshold=%.2f trade=$%s max_price=%s already_traded=%d",
             THRESHOLD, TRADE_USD, MAX_PRICE, len(done))

    with PolySimClient() as client:
        log.info("Balance: %s", client.me().get("balance"))
        while True:
            try:
                windows = client.list_updown(asset="BTC", interval="daily", live=True)
                for w in windows:
                    cid = w.get("condition_id")
                    if not cid or cid in done:
                        continue
                    prices = get_prices(w)
                    hits = {s: p for s, p in prices.items() if p >= THRESHOLD}
                    if not hits:
                        continue
                    side = max(hits, key=hits.get).capitalize()  # "Up" / "Down"
                    log.info("%s hit %.3f on %s -> buying $%s", side, hits[side.lower()],
                             w.get("slug"), TRADE_USD)
                    try:
                        fill = retry_on_market_warmup(
                            lambda: client.place_order(
                                market_id=cid, side="BUY", outcome=side,
                                amount=TRADE_USD, price=MAX_PRICE,
                            ),
                            attempts=6, base_delay=2.0,
                        )
                        log.info("ORDER OK: %s", fill)
                    except RateLimitError as e:
                        log.error("Rate limited (%ss). Will retry later.", e.retry_after)
                        time.sleep(min(float(e.retry_after or 60), 300))
                        continue  # not marked done, retries
                    except PolySimError as e:
                        log.error("Order failed (%s): %s", getattr(e, "status_code", "?"), e)
                    done.add(cid)  # one attempt per market, avoids spam loops
                    save_state(done)
            except RateLimitError as e:
                time.sleep(min(float(e.retry_after or 30), 300))
            except Exception as e:
                log.error("Loop error: %s", e)
                time.sleep(15)
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
