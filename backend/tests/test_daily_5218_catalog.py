"""No-network replay of official documentation structure and the catalog worker."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from scripts.daily_5218_catalog import (
    CAPABILITY,
    PRICE,
    ROUTE,
    active_price,
    check_due,
    confirm,
    download,
    maintain,
)
from scripts.daily_5218_policy import PreferenceStore, Purpose

PRICES = """
<main><p>All prices in USD</p><table>
<tr><th>Model</th><th>deepseek-flash</th><th>another-model</th></tr>
<tr><td>Context Length</td><td>1M</td><td>1M</td></tr>
<tr><td rowspan="3">Prices</td><td>1M Tokens Input (Cache Hit)</td><td>$0.02</td><td>$0.03</td></tr>
<tr><td>1M Tokens Input (Cache Miss)</td><td>$0.20</td><td>$0.30</td></tr>
<tr><td>1M Tokens Output</td><td>$0.40</td><td>$0.50</td></tr>
</table></main>
"""
CAPABILITIES = "<main><code>POST /responses</code><p>json_schema max_output_tokens</p></main>"


class WorkerStopped(Exception):
    pass


def test_weekly_worker_restart_and_price_confirmation(tmp_path):
    tmp_path.chmod(0o700)
    owner = uuid4()
    store = PreferenceStore(tmp_path)
    store.update(owner, lambda old: old.model_copy(update={"routes": {Purpose.CLASSROOM: ROUTE}}))
    now = datetime(2026, 12, 29, tzinfo=UTC)
    calls = []
    price, capability = PRICES, CAPABILITIES

    async def fetch(url):
        calls.append(url)
        if price is None:
            raise OSError("fixed outage")
        return {PRICE: price, CAPABILITY: capability}[url]

    async def sleep(seconds):
        assert seconds == 600
        raise WorkerStopped

    def restart():
        with pytest.raises(WorkerStopped):
            asyncio.run(maintain(PreferenceStore(tmp_path), owner, clock=lambda: now,
                                 fetch=fetch, sleep=sleep))
        fresh = store.read(owner)
        assert fresh.paused
        return fresh.catalog[ROUTE]

    first = restart()
    assert calls == [PRICE, CAPABILITY]
    assert active_price(first, now) is None and first.pending is not None
    confirm(store, owner, first.pending, now)
    restart()
    assert len(calls) == 2

    now += timedelta(days=7)
    price = PRICES.replace("$0.20", "$0.15")
    cheaper = restart()
    assert active_price(cheaper, now).input_micros == 150000
    assert active_price(cheaper, now).cache_hit_micros == 20000

    now += timedelta(days=7)
    price = None
    outage = restart()
    assert not outage.source_available and active_price(outage, now) == cheaper.accepted
    assert outage.next_check_at == now + timedelta(hours=1)
    now += timedelta(days=1)
    assert active_price(restart(), now) is None

    now += timedelta(hours=1)
    price = PRICES
    increased = restart()
    assert increased.pending.input_micros == 200000
    assert active_price(increased, now) is None
    with pytest.raises(ValueError):
        confirm(store, owner, first.pending, now)
    confirm(store, owner, increased.pending, now)

    now += timedelta(days=7)
    capability = CAPABILITIES.replace("</main>", "<p>New limits</p></main>")
    changed = restart()
    assert changed.pending is not None
    assert active_price(changed, now) is None
    now += timedelta(days=7)
    capability = "<main>Error page</main>"
    malformed = restart()
    assert malformed.pending == changed.pending and not malformed.source_available
    with pytest.raises(ValueError):
        confirm(store, owner, changed.pending, now)
    assert calls == [PRICE, CAPABILITY] * 7
    assert store.read(uuid4()).catalog == {}


@pytest.mark.parametrize(("price", "capability"), [
    (PRICES.replace("$0.20", "$0.50"), None),
    (None, CAPABILITIES.replace("</main>", "<p>New terms</p></main>")),
    (PRICES, "<main>Unavailable</main>"),
    ("<main>No price table</main>", CAPABILITIES),
])
def test_conflicting_evidence_survives_subsequent_outage(tmp_path, price, capability):
    tmp_path.chmod(0o700)
    owner = uuid4()
    store = PreferenceStore(tmp_path)
    store.update(owner, lambda old: old.model_copy(update={"routes": {Purpose.CLASSROOM: ROUTE}}))
    now = datetime(2026, 12, 29, tzinfo=UTC)

    def check(pricing, features):
        async def fetch(url):
            page = {PRICE: pricing, CAPABILITY: features}[url]
            if page is None:
                raise TimeoutError
            return page

        assert asyncio.run(check_due(PreferenceStore(tmp_path), owner, now=now, fetch=fetch))
        return store.read(owner).catalog[ROUTE]

    original = check(PRICES, CAPABILITIES).pending
    confirm(store, owner, original, now)
    now += timedelta(days=7)
    for pages in [(price, capability), (None, None), (PRICES, None)]:
        state = check(*pages)
        assert state.accepted == original and original.expires_at > now
        assert state.recheck_required and state.pending is None
        assert active_price(state, now) is None
        now += timedelta(hours=1)

    restored = check(PRICES.replace("$0.20", "$0.50"), CAPABILITIES)
    assert not restored.recheck_required and restored.pending.input_micros == 500000
    assert active_price(restored, now) is None
    confirm(store, owner, restored.pending, now)
    assert active_price(store.read(owner).catalog[ROUTE], now) == restored.pending


def test_transport_uses_only_pinned_uncredentialed_get():
    seen = []

    def redirect(request):
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://example.invalid"})

    transport = httpx.MockTransport(redirect)
    with pytest.raises(ValueError, match="Unexpected official source"):
        asyncio.run(download("https://example.invalid", transport=transport))
    with pytest.raises(ValueError, match="Unexpected official documentation"):
        asyncio.run(download(PRICE, transport=transport))
    (request,) = seen
    assert request.method == "GET" and str(request.url) == PRICE
    assert not request.content
    assert "authorization" not in request.headers and "cookie" not in request.headers
