import importlib.util
import json
from pathlib import Path
import subprocess
import types
import unittest
from unittest.mock import patch

from app.services import research


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "collect_research.py"
spec = importlib.util.spec_from_file_location("research_collector", SCRIPT)
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class ResearchCollectorTest(unittest.TestCase):
    inputs = {"symbol": "NASDAQ:RKLB", "market": "us", "query": "Rocket Lab RKLB", "since": "2026-11-01", "through": "2026-11-22", "company_url": "https://cn.tradingview.com/symbols/NASDAQ-RKLB/"}

    def test_company_rejects_nonpublic_hosts_credentials_and_hidden_paths_before_dns(self):
        with patch.object(collector.socket, "getaddrinfo") as dns:
            for url in ("https://127.0.0.1/", "https://cn.tradingview.com@127.0.0.1/", "https://cn.tradingview.com/account/", "https://cn.tradingview.com/symbols/NASDAQ-RKLB/?token=synthetic", "https://evil.tradingview.com/symbols/NASDAQ-RKLB/", "http://cn.tradingview.com/symbols/NASDAQ-RKLB/"):
                with self.subTest(url=url), self.assertRaises(collector.CollectionError):
                    collector.validate_company_url(url)
            dns.assert_not_called()
        with patch.object(collector.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(collector.CollectionError):
                collector.validate_company_url(self.inputs["company_url"])

    def test_robots_denied_page_is_never_requested(self):
        with patch.object(collector, "fetch_page", return_value=("User-agent: *\nDisallow: /symbols/", "https://cn.tradingview.com/robots.txt")) as fetch:
            result = collector.collect_company(self.inputs)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["items"], [])
        fetch.assert_called_once_with("https://cn.tradingview.com/robots.txt")

    def test_profile_is_preserved_if_static_financials_missing(self):
        with patch.object(collector, "fetch_page", side_effect=[("User-agent: *\nAllow: /", "https://cn.tradingview.com/robots.txt"), ("synthetic profile", self.inputs["company_url"]), ("synthetic financials", self.inputs["company_url"] + "financials-overview/")]), patch.object(collector, "extract_company", side_effect=[{"title": "Synthetic profile", "url": self.inputs["company_url"]}, None]):
            result = collector.collect_company(self.inputs)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["items"]), 1)
        self.assertIn("静态页面没有可读取的财务表格", result["note"])

    def test_news_passes_dates_to_public_search_and_excludes_social_posts(self):
        with patch.object(collector, "public_search", return_value=[{"title": "Synthetic company release", "url": "https://example.com/story", "text": "Source excerpt", "published_at": "2026-11-20"}, {"title": "Unverified social post", "url": "https://www.reddit.com/r/stocks/example"}]) as search:
            result = collector.collect_news(self.inputs)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([item["title"] for item in result["items"]], ["Synthetic company release"])
        self.assertIn("after:2026-11-01", search.call_args.args[0])
        self.assertIn("before:2026-11-23", search.call_args.args[0])
        self.assertEqual(result["items"][0]["summary"], "Source excerpt")

    def test_social_fails_honestly_when_all_public_sources_fail(self):
        hackernews = types.SimpleNamespace(http=types.SimpleNamespace(request=lambda *args, **kwargs: None), search_hackernews=lambda *args, **kwargs: {"hits": [], "error": "synthetic"}, parse_hackernews_response=lambda *args, **kwargs: [])
        stocktwits = types.SimpleNamespace(search_stocktwits=lambda *args, **kwargs: {"messages": [], "error": "synthetic"}, parse_stocktwits_response=lambda *args, **kwargs: [])
        library = types.ModuleType("lib")
        library.hackernews = hackernews
        library.stocktwits = stocktwits
        with patch.dict("sys.modules", {"lib": library}), patch.object(collector, "public_search", side_effect=RuntimeError("synthetic")), patch.object(collector.sys, "path", collector.sys.path.copy()):
            result = collector.collect_social(self.inputs, "synthetic-unused")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["items"], [])
        self.assertIn("未绕过访问限制", result["note"])

    @unittest.skipUnless(research.tools_python(research.tools_dir()).is_file(), "isolated research parser not installed")
    def test_real_scrapling_parser_keeps_periods_units_and_excludes_hidden_tables(self):
        program = "import importlib.util,json,sys; spec=importlib.util.spec_from_file_location('collector',sys.argv[1]); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); print(json.dumps(module.extract_company(sys.stdin.read(),'https://cn.tradingview.com/symbols/NASDAQ-RKLB/',financials=True)))"
        markup = '<html><title>Synthetic financials</title><main><table><tr><th>Metric</th><td>2026 Q2</td><td>2026 Q1</td></tr><tr><th>Revenue (USD)</th><td>100 million</td><td>90 million</td></tr></table><div hidden><table><tr><td>Hidden</td><td>999</td></tr></table></div><script>secretFinance=999</script></main></html>'
        result = subprocess.run([str(research.tools_python(research.tools_dir())), "-I", "-X", "utf8", "-c", program, str(SCRIPT)], input=markup.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, env=research.clean_environment(research.tools_dir()), check=True)
        item = json.loads(result.stdout)
        self.assertEqual(item["fields"], [{"label": "Metric", "value": "2026 Q2 | 2026 Q1"}, {"label": "Revenue (USD)", "value": "100 million | 90 million"}])
        self.assertNotIn("published_at", item)
        self.assertNotIn("secretFinance", json.dumps(item))


if __name__ == "__main__":
    unittest.main()
