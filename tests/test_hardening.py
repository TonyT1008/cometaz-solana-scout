"""Regression tests for Jimmy's review list (P1-P3). No network calls."""
import json
import threading
import unittest
import urllib.error
from unittest import mock

import app
import cometaz


def pool(**kw):
    base = {"pool_address": "Pool1111111111111111111111111111111111111",
            "token_address": "Mint1111111111111111111111111111111111111",
            "symbol": "TEST", "pair": "TEST / SOL", "price_usd": 1.0,
            "reserve_usd": 600_000, "volume_24h_usd": 300_000}
    base.update(kw)
    return base


def candles(n, start_ts=1_700_000_000, step=3600):
    return [{"ts": start_ts + i * step, "open": 1.0, "high": 1.01,
             "low": 0.99, "close": 1.0, "volume": 1000.0} for i in range(n)]


GOOD_INFO = {"gt_score": 80, "mint_authority": "no", "freeze_authority": "no",
             "is_honeypot": False,
             "holders": {"count": 5000,
                         "distribution_percentage": {"top_10": "20"}}}


class TestSeg(unittest.TestCase):
    def test_valid_address_passes(self):
        mint = app.WATCHLIST_MINTS[0]
        self.assertEqual(app.seg(mint), mint)

    def test_special_chars_rejected(self):
        for bad in ["../etc", "a/b", "x?y=1", "a#b", "", None, "short"]:
            with self.assertRaises(ValueError):
                app.seg(bad)


class TestEvaluateHardening(unittest.TestCase):
    def test_unclosed_candles_not_used(self):
        now = 1_700_000_000 + 10 * 3600
        # 30 candles but only 10 completed at `now`
        out = app.evaluate(pool(), candles(30), GOOD_INFO, 10_000, now_ts=now)
        self.assertEqual(out["decision"], "REJECTED")
        self.assertIsNone(out["signal"])

    def test_token_info_unavailable_rejected(self):
        now = 1_700_000_000 + 40 * 3600
        out = app.evaluate(pool(), candles(30), None, 10_000, now_ts=now)
        self.assertEqual(out["decision"], "REJECTED")
        self.assertTrue(any("Token Info unavailable" in r
                            for r in out["reject_reasons"]))


class TestExclusionByMint(unittest.TestCase):
    def test_same_symbol_different_mint_independent(self):
        fake_usdc = pool(symbol="USDC",
                         token_address="Fake111111111111111111111111111111111111")
        self.assertNotIn(fake_usdc["token_address"], app.EXCLUDE_MINTS)
        real_usdc = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
        self.assertIn(real_usdc, app.EXCLUDE_MINTS)


class TestFetchRetry(unittest.TestCase):
    def test_429_retried_then_success(self):
        calls = {"n": 0}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "slow", {}, None)
            return Resp()

        with mock.patch("app.urllib.request.urlopen", fake_urlopen), \
             mock.patch("app.time.sleep", lambda s: None):
            self.assertEqual(app.fetch_json("https://example.com"), {"ok": True})
        self.assertEqual(calls["n"], 2)

    def test_404_not_retried(self):
        def fake_urlopen(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 404, "no", {}, None)

        with mock.patch("app.urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(urllib.error.HTTPError):
                app.fetch_json("https://example.com")


class TestSingleFlight(unittest.TestCase):
    def test_concurrent_scan_runs_once(self):
        runs = {"n": 0}
        lock = threading.Lock()

        def fake_uncached(mode, capital, cache_key):
            with lock:
                runs["n"] += 1
            app._cache[cache_key] = (app.time.time(), {"mode": mode})
            return {"mode": mode}

        app._cache.pop(("preview", 10_000.0), None)
        with mock.patch("app._scan_uncached", fake_uncached):
            threads = [threading.Thread(target=app.scan,
                                         args=("preview", 10_000.0))
                       for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(runs["n"], 1)
        app._cache.pop(("preview", 10_000.0), None)


class TestCollectorResilience(unittest.TestCase):
    def _collector(self):
        with mock.patch.dict("os.environ", {"COINGECKO_API_KEY": "test"}):
            return cometaz.Collector()

    def test_megafilter_page_failure_continues(self):
        col = self._collector()
        page = {"n": 0}

        def fake_get(path):
            if "megafilter" in path:
                page["n"] += 1
                if page["n"] == 1:
                    raise RuntimeError("boom")
                return {"data": [], "included": []}
            return {"data": [], "included": []}

        with mock.patch.object(col, "get", fake_get):
            pools = col.discover()
        self.assertEqual(pools, [])
        self.assertTrue(any("megafilter page 1" in e for e in col.errors))

    def test_calls_counter_thread_safe(self):
        col = self._collector()
        with mock.patch.object(col.src, "_get", lambda path, on_attempt=None: (on_attempt() if on_attempt else None, {})[1]):
            threads = [threading.Thread(target=col.get, args=("/x",))
                       for _ in range(50)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(col.calls, 50)


class TestChartXss(unittest.TestCase):
    def test_write_outputs_escapes_symbol(self):
        import tempfile
        from pathlib import Path
        evil = "</script><script>alert(1)</script>"
        snapshot = {
            "generated_at_utc": "2026-12-11T00:00:00+00:00",
            "universe_mints": 1, "preliminary": 1, "api_calls": 1,
            "sol_benchmark_pool": "SOL / USDC", "sol_rate_series": [1.0, 1.1],
            "stable": [{"grade": "A", "symbol": evil, "score": 80,
                        "price_usd": 1.0, "reserve_usd": 600_000,
                        "volume_24h_usd": 300_000, "holders": 5000,
                        "top10_pct": 20.0,
                        "metrics": {"rel_rate_change_pct": {"24h": 1.0, "168h": 2.0},
                                    "pf_last_pct": 1.0, "ema20_above_ema50": True,
                                    "volume_ratio_vs_median_day": 1.0,
                                    "distance_to_14d_high_pct": -10.0,
                                    "atr_pct_4h": 2.0, "rel_series": [1.0, 1.2]}}],
            "emerging": [], "rejected": [], "meme_watch": [], "errors": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cometaz, "ROOT", Path(tmp)):
                out = cometaz.write_outputs(snapshot)
            html = (out / "chart.html").read_text()
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("<script>alert(1)", html)


class TestBenchmarkResilience(unittest.TestCase):
    def _run_with_collector(self, col):
        with mock.patch.object(cometaz, "Collector", return_value=col):
            return cometaz.run_snapshot()

    def _collector(self, get_impl):
        with mock.patch.dict("os.environ", {"COINGECKO_API_KEY": "test"}):
            col = cometaz.Collector()
        col.discover = lambda: []
        col.get = get_impl
        return col

    def test_sol_pool_fetch_error_structured(self):
        def boom(path):
            raise RuntimeError("api down")
        snap = self._run_with_collector(self._collector(boom))
        self.assertEqual(snap["stable"], [])
        self.assertTrue(any("SOL benchmark pool fetch failed" in e
                            for e in snap["errors"]))

    def test_sol_candles_error_structured(self):
        sol_pool_payload = {
            "data": [{"attributes": {"address": "Pool1111111111111111111111111111111111111",
                                     "name": "SOL / USDC",
                                     "base_token_price_usd": "100",
                                     "reserve_in_usd": "1000000",
                                     "volume_usd": {"h24": "500000"}},
                      "relationships": {"base_token": {"data": {"id": "solana_" + cometaz.WSOL}},
                                        "quote_token": {"data": {"id": "solana_x"}},
                                        "dex": {"data": {"id": "raydium"}}}}],
            "included": [{"id": "solana_" + cometaz.WSOL,
                          "attributes": {"address": cometaz.WSOL, "symbol": "SOL"}},
                         {"id": "solana_x", "attributes": {"symbol": "USDC"}}],
        }
        col = self._collector(lambda path: sol_pool_payload)
        col.candles_4h = mock.Mock(side_effect=RuntimeError("candles down"))
        snap = self._run_with_collector(col)
        self.assertTrue(any("SOL benchmark candles failed" in e
                            for e in snap["errors"]))


class TestScanResilience(unittest.TestCase):
    def test_one_candidate_candle_error_keeps_other(self):
        good = pool(symbol="GOOD")
        bad = pool(symbol="BAD",
                   pool_address="Bad11111111111111111111111111111111111111",
                   token_address="BadMint1111111111111111111111111111111111")
        now = int(app.time.time())
        good_candles = [{"ts": now - (40 - i) * 3600, "open": 1.0, "high": 1.01,
                         "low": 0.99, "close": 1.0, "volume": 1000.0}
                        for i in range(40)]

        class FakeSource:
            label = "fake"
            errors = []
            def discover(self): return [good, bad]
            def candles(self, addr):
                if addr == bad["pool_address"]:
                    raise RuntimeError("no candles")
                return good_candles
            def token_info(self, addr): return GOOD_INFO

        app._cache.pop(("preview", 10_000.0), None)
        with mock.patch("app.Source", return_value=FakeSource()):
            result = app.scan("preview", 10_000.0)
        app._cache.pop(("preview", 10_000.0), None)
        by_symbol = {c["symbol"]: c for c in result["candidates"]}
        self.assertEqual(by_symbol["BAD"]["decision"], "REJECTED")
        self.assertNotEqual(by_symbol["GOOD"]["decision"], "REJECTED")
        self.assertTrue(result["errors"])

    def test_preview_discovery_page_error_continues(self):
        src = app.Source("preview")
        page_payload = {"data": [{"attributes": {
            "address": "Pool1111111111111111111111111111111111111",
            "name": "TEST / SOL", "base_token_price_usd": "1",
            "reserve_in_usd": "600000", "volume_usd": {"h24": "300000"}},
            "relationships": {"base_token": {"data": {"id": "solana_Mint1111111111111111111111111111111111111"}},
                              "quote_token": {"data": {"id": "solana_x"}},
                              "dex": {"data": {"id": "raydium"}}}}],
            "included": [{"id": "solana_Mint1111111111111111111111111111111111111",
                          "attributes": {"address": "Mint1111111111111111111111111111111111111",
                                         "symbol": "TEST"}}]}
        calls = {"n": 0}

        def fake_get(path, on_attempt=None):
            if "trending_pools" in path:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("page1 down")
                return page_payload
            return {"data": [], "included": []}

        with mock.patch.object(src, "_get", fake_get), \
             mock.patch.object(src, "watchlist_pools", return_value=[]):
            pools = src.discover()
        self.assertEqual(len(pools), 1)
        self.assertTrue(any("trending page 1" in e for e in src.errors))


class TestApiCallCounting(unittest.TestCase):
    def test_retry_counts_each_attempt(self):
        with mock.patch.dict("os.environ", {"COINGECKO_API_KEY": "test"}):
            col = cometaz.Collector()
        attempts = {"n": 0}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        def fake_urlopen(req, timeout=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "slow", {}, None)
            return Resp()

        with mock.patch("app.urllib.request.urlopen", fake_urlopen), \
             mock.patch("app.time.sleep", lambda s: None):
            col.get("/onchain/pools/megafilter")
        self.assertEqual(col.calls, 2)


class TestExclusionBothFlows(unittest.TestCase):
    def test_all_exclude_mints_filtered(self):
        self.assertGreaterEqual(len(app.EXCLUDE_MINTS), 17)
        for mint in app.EXCLUDE_MINTS:
            self.assertTrue(app._BASE58.match(mint), mint)


class TestHandlerEndpoints(unittest.TestCase):
    def test_health_and_bad_mode(self):
        import http.client
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path, want in [("/api/health", 200),
                               ("/api/scan?mode=bogus", 400),
                               ("/api/scan?mode=sample", 200)]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", path)
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, want, path)
                conn.close()
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
