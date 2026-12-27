"""Offline unit tests for Grok Bot deterministic helper scripts."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "config" / "grok-bot" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from lib import common


def _load_script(filename: str) -> ModuleType:
    """Import a hyphenated script by filename for unit testing."""
    mod_name = filename.replace("-", "_").replace(".py", "")
    spec = importlib.util.spec_from_file_location(mod_name, SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mw_score = _load_script("market-wrap-scoreboard.py")
mw_fmt = _load_script("market-wrap-format.py")
mb_fmt = _load_script("morning-brief-format.py")
sw_fetch = _load_script("sale-watch-fetch.py")
sw_final = _load_script("sale-watch-finalize.py")
audit_diff = _load_script("automation-audit-diff.py")
rep_log = _load_script("reporter-log.py")
health_rollup = _load_script("health-rollup.py")
wealth_drift = _load_script("wealth-drift.py")


class TestCommonAndState(unittest.TestCase):
    """Test ET date helpers, unified state guard, and atomic writes."""

    def test_week_start_and_next_week(self) -> None:
        self.assertEqual(common.week_start_et("2026-12-27"), dt.date(2026, 12, 21))
        self.assertEqual(common.week_start_et("2026-12-21"), dt.date(2026, 12, 21))
        self.assertEqual(
            common.next_week_range("2026-12-25"),
            ("2026-12-28", "2027-01-01"),
        )

    def test_daily_and_weekly_state_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "run-state.json"
            self.assertFalse(
                common.check_state(state_path, mode="daily", target_date="2026-12-27")[
                    "already_done"
                ]
            )
            payload = common.write_state(
                state_path,
                status="completed",
                date="2026-12-27",
                week_start="2026-12-21",
            )
            self.assertEqual(payload["status"], "completed")
            self.assertIn("updatedAt", payload)
            self.assertTrue(
                common.check_state(state_path, mode="daily", target_date="2026-12-27")[
                    "already_done"
                ]
            )
            self.assertFalse(
                common.check_state(state_path, mode="daily", target_date="2026-12-28")[
                    "already_done"
                ]
            )
            self.assertTrue(
                common.check_state(state_path, mode="weekly", target_date="2026-12-25")[
                    "already_done"
                ]
            )
            self.assertFalse(
                common.check_state(state_path, mode="weekly", target_date="2026-12-28")[
                    "already_done"
                ]
            )

    def test_state_cli_and_sync_sh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "cli-state.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "state.py"),
                    "write",
                    str(state_path),
                    "--status",
                    "completed",
                    "--date",
                    "2026-12-27",
                    "--week-start",
                    "auto",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            written = json.loads(proc.stdout)
            self.assertEqual(written["weekStart"], "2026-12-21")

            chk = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "state.py"),
                    "check",
                    str(state_path),
                    "--mode",
                    "weekly",
                    "--date",
                    "2026-12-27",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(json.loads(chk.stdout)["already_done"])

            sync = subprocess.run(
                [str(SCRIPTS_DIR / "sync.sh"), tmp],
                capture_output=True,
                text=True,
                check=True,
            )
            sync_out = json.loads(sync.stdout)
            self.assertFalse(sync_out["synced"])
            self.assertEqual(sync_out["reason"], "not a git repository")


class TestMarketWrap(unittest.TestCase):
    """Test Treasury/PMMS parsers and Weekly Market Wrap email formatting."""

    def test_treasury_and_pmms_parsers(self) -> None:
        treasury_csv = (
            'Date,"1 Mo","2 Yr","10 Yr"\n'
            "12/24/2026,4.35,4.85,5.04\n"
            "12/18/2026,4.31,4.80,4.98\n"
        )
        res = mw_score.parse_treasury_csv(
            treasury_csv,
            dt.date(2026, 12, 21),
            dt.date(2026, 12, 25),
        )
        self.assertEqual(res["us2y"]["value"], 4.85)
        self.assertEqual(res["us2y"]["change_bp"], 5)
        self.assertEqual(res["us10y"]["value"], 5.04)
        self.assertEqual(res["us10y"]["change_bp"], 6)

        pmms_csv = (
            "date,pmms30,pmms30p,pmms15\n12/17/2026,7.15,,6.55\n12/24/2026,7.21,,6.59\n"
        )
        pmms = mw_score.parse_freddie_pmms_csv(pmms_csv)
        self.assertEqual(pmms["value"], 7.21)
        self.assertEqual(pmms["change_bp"], 6)

    def test_market_wrap_formatter(self) -> None:
        scoreboard = {
            "weekStart": "2026-12-21",
            "weekEnd": "2026-12-25",
            "assets": {
                "sp500": {"label": "S&P 500", "value": 7430.93, "change_pct": 1.78},
                "vix": {"label": "VIX", "value": 14.82, "change_points": -2.57},
                "us10y": {"label": "10-Year Treasury", "value": 5.04, "change_bp": 6},
            },
            "best_sectors": [{"name": "Communication Services", "change_pct": 3.54}],
            "worst_sectors": [{"name": "Technology", "change_pct": -0.42}],
        }
        model = {
            "key_themes": [
                "Holiday-shortened week closed higher on broad cyclical gains."
            ],
            "watch_next_week": ["Initial jobless claims and ISM manufacturing."],
            "further_ahead": ["January payrolls report on Jan 8."],
            "sources": ["Yahoo Finance", "U.S. Treasury", "Freddie Mac"],
        }
        out = mw_fmt.format_market_wrap(scoreboard, model)
        self.assertEqual(
            out["subject"], "Weekly Market Wrap — Week Ended Friday, December 25"
        )
        self.assertTrue(out["within_limit"])
        self.assertIn("S&P 500: 7,430.93 (+1.78%)", out["text_body"])
        self.assertIn("VIX: 14.82 (-2.57 pts)", out["text_body"])
        self.assertNotIn("<style", out["html_body"])
        self.assertIn("<strong>Scoreboard</strong>", out["html_body"])


class TestMorningBriefFormat(unittest.TestCase):
    """Test Morning Brief formatter constraints."""

    def test_valid_brief_and_validation_warnings(self) -> None:
        payload = {
            "subject": "Morning Brief — Sunday, December 27",
            "today": ["Feast of the Holy Family."],
            "todays_saint": [
                "Saint and rank: St. John, Apostle and Evangelist (Feast).",
                "Patronage: Writers and theologians.",
                "Lived: First century.",
                "Life: Beloved disciple and author of the Fourth Gospel.",
            ],
            "weather": "Milton, GA: High 61F, sunny, no active alerts.",
            "calendar": [{"time": "09:30-10:30", "title": "Mass"}],
            "tasks": {"overdue": ["Pay water bill"], "due_today": ["Prep week"]},
            "world_news": ["Quiet global markets after holiday week."],
        }
        out = mb_fmt.format_morning_brief(payload)
        self.assertTrue(out["valid"])
        self.assertIn("Overdue\n  - Pay water bill", out["text_body"])
        self.assertIn("Due today\n  - Prep week", out["text_body"])

        bad = {
            **payload,
            "top_sales": ["Should not be allowed"],
            "calendar": [{"time": "9:30 AM", "title": "Bad time format"}],
        }
        bad_out = mb_fmt.format_morning_brief(bad)
        self.assertFalse(bad_out["valid"])
        self.assertTrue(any("top_sales" in w for w in bad_out["warnings"]))
        self.assertTrue(any("Non-24-hour" in w for w in bad_out["warnings"]))


class TestSaleWatch(unittest.TestCase):
    """Test Sale Watch parsing, classification, and markdown finalization."""

    SAMPLE_MD = (
        "---\nname: sale-watch-state\n---\n\n# Sale Watch State\n\n"
        "## Monitored Shops\n\n- Tecovas\n- Aran Crafts\n\n"
        "## Active Sales\n\nCurrent qualifying sales.\n\n"
        "- **Tecovas**: Old sale. [Shop](https://www.tecovas.com/shop?collection=last-call)\n\n"
        "*Updated December 26, 2026 (ET). Only currently active qualifying online sales shown.*\n\n"
        "#ai #lists\n"
    )

    def test_parse_and_classify(self) -> None:
        shops = sw_fetch.parse_monitored_shops(self.SAMPLE_MD)
        self.assertEqual(len(shops), 2)
        self.assertEqual(
            shops[0]["url"], "https://www.tecovas.com/shop?collection=last-call"
        )
        self.assertEqual(shops[1]["url"], "https://arancrafts.com/sale/")

        text = sw_fetch.strip_html_to_text(
            "<html><script>x=1</script><body><p>Winter Sale 50% off!</p></body></html>"
        )
        self.assertEqual(text, "Winter Sale 50% off!")

        long_body = "Big winter clearance event on knitwear and boots. " * 10
        cls1, _, _ = sw_fetch.classify_response(200, long_body, None, long_body)
        self.assertEqual(cls1, "unchanged")
        cls2, _, _ = sw_fetch.classify_response(
            200, long_body + "\nExtra 20% off", None, long_body
        )
        self.assertEqual(cls2, "changed")
        cls3, _, _ = sw_fetch.classify_response(403, "", "HTTP 403", long_body)
        self.assertEqual(cls3, "needs_browser_or_search")

    def test_finalize_sorts_and_preserves_tags(self) -> None:
        updated = sw_final.update_sale_watch_markdown(
            self.SAMPLE_MD,
            [
                {
                    "shop": "Tecovas",
                    "description": "Last Call.",
                    "url": "https://tecovas.com",
                },
                {
                    "shop": "Aran Crafts",
                    "description": "Up to 79% off.",
                    "url": "https://arancrafts.com/sale/",
                },
            ],
            date_str="2026-12-27",
        )
        self.assertLess(updated.index("**Aran Crafts**"), updated.index("**Tecovas**"))
        self.assertIn("*Updated December 27, 2026 (ET).", updated)
        self.assertIn("#ai #lists", updated)


class TestPerBotHelpers(unittest.TestCase):
    """Test Reporter log trim, Health rollup, Wealth drift, and Audit notes diff."""

    def test_reporter_log_trim_and_dedupe(self) -> None:
        md = (
            "# reported\n\n## New entries\n\n"
            "2026-10-01 | Sports | REPORTED | Old item | <https://example.com/old>\n"
            "2026-12-20 | Local | REPORTED | Fresh item | <https://example.com/fresh>\n"
            "2026-12-20 | Local | REPORTED | Fresh item | <https://example.com/fresh>\n"
        )
        trimmed, stats = rep_log.trim_log_markdown(md, days=30, today="2026-12-27")
        self.assertEqual(stats, {"kept": 1, "removed_old": 1, "removed_duplicates": 1})
        self.assertNotIn("Old item", trimmed)
        self.assertEqual(trimmed.count("Fresh item"), 1)

    def test_health_rollup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daily_dir = Path(tmp)
            (daily_dir / "2026-12-25.md").write_text(
                "# 2026-12-25\n"
                "- Breakfast 500: Caffeine 100 mg by Nutricost x2.\n"
                "- Total 2,400 kcal. Protein 110 g, carbs 240 g, fat 120 g, fiber 12 g, sodium 4,000 mg, lactose 2 g.\n"
                "- Caffeine 380 mg logged.\n"
                "- Water: 2. Weight: 171.8 lb. Steps 7,500.\n"
                "- Likely triggers: high total fat (120 g), dairy/lactose exposure, caffeine 380 mg.\n",
                encoding="utf-8",
            )
            rollup = health_rollup.build_rollup(
                daily_dir, days=2, end_date="2026-12-26"
            )
            self.assertEqual(rollup["days_logged"], 1)
            self.assertEqual(rollup["missing_dates"], ["2026-12-26"])
            self.assertEqual(rollup["averages"]["calories"], 2400.0)
            self.assertEqual(rollup["averages"]["caffeine_mg"], 380.0)
            self.assertIn("high_fat", rollup["trigger_counts"])

    def test_wealth_drift(self) -> None:
        md = (
            "# Portfolio Allocations\n\n*Last updated: 10/03/2026*\n\n"
            "### Brokerage\n- VTI: 80 shares\n- VXUS: 15 shares\n- SGOV: 5 shares\n"
            "### 529\n- NH Total Market Index: 50 shares\n"
        )
        parsed = wealth_drift.parse_portfolio_markdown(md)
        self.assertEqual(parsed["last_updated"], "2026-10-03")
        self.assertEqual(len(parsed["excluded"]), 1)
        drift = wealth_drift.compute_drift(
            parsed,
            {"VTI": 100.0, "VXUS": 100.0, "SGOV": 100.0},
        )
        self.assertEqual(drift["total_core_value"], 10000.0)
        self.assertEqual(drift["allocations"]["us_equity"]["drift_pct_pts"], 0.0)
        self.assertEqual(drift["allocations"]["intl_equity"]["drift_pct_pts"], 0.0)
        self.assertEqual(drift["allocations"]["cash_short_term"]["drift_pct_pts"], 0.0)

    def test_audit_list_changed_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "Note.md"
            p.write_text("# Test\n", encoding="utf-8")
            changed = audit_diff.list_changed_notes(Path(tmp), dt.date(2020, 1, 1))
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0]["path"], "Note.md")


if __name__ == "__main__":
    unittest.main()
