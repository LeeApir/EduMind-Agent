"""Read-only maintenance of the pinned DeepSeek direct Responses catalog."""

import asyncio
import fcntl
import hashlib
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from html.parser import HTMLParser
from uuid import UUID

import httpx

from scripts.daily_5218_policy import CatalogState, PreferenceStore, PricingEvidence, catalog_verdict

ROUTE = "deepseek-flash/responses"
PRICE = "https://api-docs.deepseek.com/quick_start/pricing"
CAPABILITY = "https://api-docs.deepseek.com/api/create-response/"
WEEK = timedelta(days=7)
RECHECK = timedelta(hours=1)
VERIFIED_WINDOW = timedelta(days=8)
MAX_PAGE = 2 * 1024 * 1024
PRICE_LABELS = ("input (cache hit)", "input (cache miss)", "output")


class OfficialPage(HTMLParser):
    """Extract visible main content and table rows from vendor documentation."""

    def __init__(self, raw: str):
        super().__init__()
        self.main = False
        self.table = None
        self.row = None
        self.cell = None
        self.tables = []
        self.parts = []
        self.notes = []
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.main = True
        elif self.main:
            if tag == "table":
                self.table = []
            elif tag == "tr" and self.table is not None:
                self.row = []
            elif tag in {"th", "td"} and self.row is not None:
                self.cell = []

    def handle_data(self, data):
        if self.main:
            self.parts.append(data)
            if self.table is None:
                self.notes.append(data)
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"th", "td"} and self.cell is not None:
            self.row.append(" ".join(" ".join(self.cell).lower().split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None
        elif tag == "main":
            self.main = False


def page_digest(raw: str) -> str:
    page = OfficialPage(raw)
    visible = " ".join(" ".join(page.parts).lower().split())
    return hashlib.sha256(json.dumps([visible, page.tables]).encode()).hexdigest()


def official_evidence(price: str, capability: str, now: datetime) -> PricingEvidence:
    pricing = OfficialPage(price)
    features = " ".join(" ".join(OfficialPage(capability).parts).lower().split())
    pricing_text = " ".join(" ".join(pricing.parts).lower().split())
    if not all(marker in features for marker in ("/responses", "json_schema", "max_output_tokens")):
        raise ValueError("Responses capability documentation is incomplete")
    if "usd" not in pricing_text:
        raise ValueError("Unverified pricing currency")
    matching = [(table, row) for table in pricing.tables for row in table
                if row and row[0] == "model" and row.count("deepseek-flash") == 1]
    if len(matching) != 1:
        raise ValueError("Official model column is ambiguous")
    table, header = matching[0]
    # The last cells of each row correspond to the model columns, after any
    # pricing section heading and unit label.
    offset = len(header) - header.index("deepseek-flash")
    rates = {}
    terms = []
    for row in table:
        if len(row) < len(header):
            terms.append(row)
            continue
        label = " ".join(row[:1 - len(header)])
        rate = next((name for name in PRICE_LABELS if name in label), None)
        if rate and ("1m tokens" in label or "million tokens" in label):
            match = re.fullmatch(r"\$(\d{1,6}(?:\.\d{1,6})?)", row[-offset])
            if rate in rates or match is None:
                raise ValueError("Ambiguous official price tier")
            rates[rate] = int(Decimal(match[1]) * 1_000_000)
            terms.append(label)
        else:
            terms.append(row)
    if rates.keys() != set(PRICE_LABELS):
        raise ValueError("Official price tier is incomplete")
    # A change anywhere in the Responses documentation or pricing terms requires
    # review, even when it turns out to be editorial.
    notes = " ".join(" ".join(pricing.notes).lower().split())
    digest = hashlib.sha256(json.dumps([features, terms, notes]).encode()).hexdigest()
    return PricingEvidence(
        route=ROUTE, currency="USD", unit="million_tokens", tier="standard",
        source=f"{PRICE} {CAPABILITY}", capability_digest=digest,
        pricing_page_digest=page_digest(price), capability_page_digest=page_digest(capability),
        verified_at=now, expires_at=now + VERIFIED_WINDOW,
        input_micros=rates["input (cache miss)"], cache_hit_micros=rates["input (cache hit)"],
        output_micros=rates["output"],
    )


async def download(url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str:
    if url not in (PRICE, CAPABILITY):
        raise ValueError("Unexpected official source")
    async with httpx.AsyncClient(transport=transport, trust_env=False,
                                 follow_redirects=False, timeout=10) as client:
        async with client.stream("GET", url) as response:
            if response.status_code in (408, 429) or response.status_code >= 500:
                raise OSError("Official documentation temporarily unavailable")
            if response.status_code != 200 or not response.headers.get("content-type", "").startswith("text/html"):
                raise ValueError("Unexpected official documentation response")
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                data.extend(chunk)
                if len(data) > MAX_PAGE:
                    raise ValueError("Official documentation exceeds limit")
    return data.decode("utf-8")


def active_price(state: CatalogState | None, now: datetime) -> PricingEvidence | None:
    if state is None or state.recheck_required or state.pending is not None or state.accepted is None:
        return None
    return state.accepted if state.accepted.verified_at <= now < state.accepted.expires_at else None


async def check_due(
    store: PreferenceStore, owner: UUID, *, now: datetime,
    fetch: Callable[[str], Awaitable[str]] = download,
) -> bool:
    settings = store.read(owner)
    previous = settings.catalog.get(ROUTE)
    if ROUTE not in settings.routes.values() or (previous and now < previous.next_check_at):
        return False

    async def read_page(url: str) -> str | None:
        try:
            async with asyncio.timeout(25):
                return await fetch(url)
        except (OSError, httpx.TransportError):
            return None
        except (ValueError, httpx.HTTPError):
            return ""  # An invalid response is evidence we cannot verify.

    # Check both sources even when the first one is down. A partial check
    # cannot extend the existing expiry or issue a candidate for approval.
    price, capability = await asyncio.gather(read_page(PRICE), read_page(CAPABILITY))
    checked = None
    recheck_required = bool(previous and previous.recheck_required)
    accepted = previous.accepted if previous else None
    if price is not None and capability is not None:
        try:
            checked = official_evidence(price, capability, now)
            recheck_required = False
        except ValueError:
            recheck_required = True
    elif accepted:
        for raw, prior_digest in ((price, accepted.pricing_page_digest),
                                  (capability, accepted.capability_page_digest)):
            if raw is not None and page_digest(raw) != prior_digest:
                recheck_required = True

    def update(current):
        if ROUTE not in current.routes.values() or current.catalog.get(ROUTE) != previous:
            return current
        accepted = previous.accepted if previous else None
        pending = previous.pending if previous else None
        if checked is not None:
            if accepted and not pending and catalog_verdict(accepted, checked, now=now) == "adopt":
                accepted = checked
            else:
                pending = checked
        state = CatalogState(
            accepted=accepted, pending=pending, checked_at=now,
            source_available=checked is not None, recheck_required=recheck_required,
            next_check_at=now + (WEEK if checked else RECHECK),
        )
        return current.model_copy(update={"catalog": {**current.catalog, ROUTE: state}})

    store.update(owner, update)
    return True


def confirmation_id(evidence: PricingEvidence) -> str:
    return hashlib.sha256(evidence.model_dump_json().encode()).hexdigest()


def confirm(store: PreferenceStore, owner: UUID, expected: PricingEvidence, now: datetime) -> None:
    def update(current):
        state = current.catalog.get(ROUTE)
        if (ROUTE not in current.routes.values() or state is None or not state.source_available
                or state.pending != expected or not expected.verified_at <= now < expected.expires_at):
            raise ValueError("Official evidence changed or expired")
        accepted = state.model_copy(update={"accepted": expected, "pending": None})
        return current.model_copy(update={"catalog": {**current.catalog, ROUTE: accepted}})

    store.update(owner, update)


async def maintain(
    store: PreferenceStore, owner: UUID, *,
    clock=lambda: datetime.now(UTC), fetch=download, sleep=asyncio.sleep,
) -> None:
    # A separate worker cannot load the application, credentials or database.
    lock_path = store._file(owner).with_suffix(".catalog.lock")
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            await check_due(store, owner, now=clock(), fetch=fetch)
            await sleep(600)
