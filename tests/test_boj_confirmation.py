"""Unchanged targets may be confirmed; new rates always require review."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest import mock

from test_yct import BOJ_POLICY, CALENDAR, FIXED_NOW, run_paths, run_successfully
import build_snapshot
import verify_snapshot
import yct_quality


def confirmation():
    return {
        "mode": "official-guideline-confirmed", "rate": BOJ_POLICY["rate"],
        "data_as_of": "2026-08-01",
        "source_url": "https://www.boj.or.jp/en/mopo/mpmdeci/mpr_2026/k260801a.pdf",
        "source_sha256": "a" * 64,
        "guideline_url": "https://www.boj.or.jp/en/index.htm",
    }


class ConfirmationTests(unittest.TestCase):
    def test_confirmation_never_creates_an_effective_date_or_a_new_rate(self):
        resolved = yct_quality.confirmed_boj_policy(BOJ_POLICY, confirmation(), FIXED_NOW)
        self.assertEqual(resolved["rate"], BOJ_POLICY["rate"])
        self.assertEqual(resolved["data_as_of"], "2026-08-01")
        self.assertNotIn("effective_from", resolved)

    def test_invalid_or_changed_confirmations_are_rejected(self):
        for changes in (
            {"rate": 1.25}, {"rate": True}, {"rate": "1.0"}, {"rate": float("nan")},
            {"data_as_of": "2026-07-31"}, {"data_as_of": "2026-08-03"},
            {"source_url": "https://www.boj.or.jp.evil.test/k260801a.pdf"},
            {"source_url": "https://www.boj.or.jp/en/mopo/mpmdeci/mpr_2026/k260801b.pdf"},
            {"source_sha256": "x" * 64}, {"guideline_url": "https://evil.test"},
            {"mode": "reviewed-policy"}, {"extra": 1},
        ):
            with self.subTest(changes=changes), self.assertRaises(yct_quality.QualityError):
                yct_quality.confirmed_boj_policy(BOJ_POLICY, dict(confirmation(), **changes), FIXED_NOW)

    def test_pending_reviewed_hike_cannot_be_confirmed_early(self):
        baseline = dict(BOJ_POLICY, schema_version=2, previous_rate=0.75, effective_from="2026-08-03")
        with self.assertRaises(yct_quality.QualityError):
            yct_quality.confirmed_boj_policy(baseline, confirmation(), FIXED_NOW)

    def test_transaction_and_validator_agree_on_confirmed_source(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = run_paths(directory)
            self.assertEqual(run_successfully(paths, boj_confirmation=confirmation()), 0)
            errors, data = verify_snapshot.validate(paths["OUT_PATH"], now=FIXED_NOW,
                                                   boj_policy_path=paths["BOJ_POLICY_PATH"])
            self.assertEqual(errors, [])
            self.assertEqual(data["rates"]["boj_source"], "official-guideline-confirmed")
            self.assertEqual(data["sources"]["boj"]["reviewed_policy_as_of"], "2026-07-31")
            self.assertEqual(data["sources"]["boj"]["data_as_of"], "2026-08-01")
            original = Path(paths["OUT_PATH"]).read_bytes()
            self.assertEqual(run_successfully(paths, boj_confirmation=confirmation()), 0)
            self.assertEqual(Path(paths["OUT_PATH"]).read_bytes(), original)
            for mutate in ("rate", "mode", "missing"):
                forged = copy.deepcopy(data)
                if mutate == "rate":
                    forged["sources"]["boj"]["policy_confirmation"]["rate"] = 1.25
                elif mutate == "mode":
                    forged["sources"]["boj"]["verification_mode"] = "reviewed-policy"
                else:
                    del forged["sources"]["boj"]["policy_confirmation"]
                forged["data_fingerprint"] = yct_quality.snapshot_fingerprint(forged)
                Path(paths["OUT_PATH"]).write_text(json.dumps(forged))
                errors, _ = verify_snapshot.validate(paths["OUT_PATH"], now=FIXED_NOW,
                                                    boj_policy_path=paths["BOJ_POLICY_PATH"])
                self.assertTrue(errors, mutate)

    def test_changed_confirmation_preserves_last_good_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = run_paths(directory)
            self.assertEqual(run_successfully(paths), 0)
            original = Path(paths["OUT_PATH"]).read_bytes()
            self.assertEqual(run_successfully(paths, boj_confirmation=dict(confirmation(), rate=1.25)), 1)
            self.assertEqual(Path(paths["OUT_PATH"]).read_bytes(), original)
            status = json.loads(Path(paths["STATUS_PATH"]).read_text())
            self.assertEqual(status["sources"]["boj"]["error_code"], "boj-confirmation")

    def test_changed_confirmed_document_is_quarantined(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = run_paths(directory)
            self.assertEqual(run_successfully(paths, boj_confirmation=confirmation()), 0)
            original = Path(paths["OUT_PATH"]).read_bytes()
            changed = dict(confirmation(), source_sha256="b" * 64)
            self.assertEqual(run_successfully(paths, boj_confirmation=changed), 1)
            self.assertEqual(Path(paths["OUT_PATH"]).read_bytes(), original)
            status = json.loads(Path(paths["STATUS_PATH"]).read_text())
            self.assertEqual(status["sources"]["boj"]["error_code"], "boj-source-hash")


class CollectorTests(unittest.TestCase):
    PDF = b"%PDF-1.7 official statement test fixture"
    INDEX = """<a href='/en/mopo/mpmdeci/mpr_2026/k260731a.pdf'>Statement on Monetary Policy</a>
    <a href='/en/mopo/mpmdeci/mpr_2026/k260801a.pdf'>Statement on Monetary Policy [PDF]</a>"""
    HOME = """<li><time datetime='2026-08-01'>Aug. 1</time>
    <a href='/en/mopo/mpmdeci/mpr_2026/k260801a.pdf'>Statement on Monetary Policy</a></li>
    <section class='policy'><h3>Guideline</h3><p>
    <a href='/en/mopo/mpmdeci/state_2026/index.htm'>The Bank will encourage the
    uncollateralized overnight call rate to remain at around 1.0 percent.</a></p></section>"""

    def collect(self, index=None, home=None, now=FIXED_NOW, policy=None, prior_confirmation=None):
        with mock.patch.object(build_snapshot, "http_get_text", side_effect=[
            self.INDEX if index is None else index, self.HOME if home is None else home,
        ]), mock.patch.object(build_snapshot, "http_get", return_value=self.PDF):
            return build_snapshot.fetch_boj_index(policy=policy or BOJ_POLICY, now=now,
                                                 prior_confirmation=prior_confirmation)

    def test_official_guideline_confirms_only_unchanged_target(self):
        result = self.collect()
        self.assertEqual(result["confirmation"]["mode"], "official-guideline-confirmed")
        self.assertEqual(result["confirmation"]["rate"], 1.0)
        resolved = yct_quality.confirmed_boj_policy(BOJ_POLICY, result["confirmation"], FIXED_NOW)
        self.assertEqual(resolved["data_as_of"], "2026-08-01")

    def test_change_notice_is_never_confirmed_by_the_old_homepage_rate(self):
        prior = self.collect()["confirmation"]
        index = self.INDEX.replace(
            "Statement on Monetary Policy [PDF]", "Change in the Guideline for Money Market Operations [PDF]"
        )
        for previous in (None, prior):
            with self.subTest(previous=bool(previous)), self.assertRaisesRegex(
                yct_quality.QualityError, "changement de directive",
            ):
                self.collect(index=index, prior_confirmation=previous)

    def test_changed_ambiguous_missing_or_stale_guideline_fails_closed(self):
        cases = (
            self.HOME.replace("1.0 percent", "1.25 percent"),
            self.HOME + self.HOME,
            self.HOME.replace("class='policy'", "class='other'"),
            self.HOME.replace("datetime='2026-08-01'", "datetime='2026-07-31'"),
            self.HOME.replace("k260801a.pdf", "k260731a.pdf"),
            self.HOME.replace("/en/mopo/mpmdeci/state_2026/index.htm", "https://evil.test/"),
            self.HOME.replace("The Bank will encourage", "The Bank would encourage"),
        )
        for home in cases:
            with self.subTest(home=home), self.assertRaises(yct_quality.QualityError):
                self.collect(home=home)

    def test_future_or_foreign_statement_and_pending_hike_fail_closed(self):
        cases = (
            {"now": datetime(2026, 7, 31, 3, tzinfo=timezone.utc)},
            {"index": self.INDEX.replace("/en/mopo/mpmdeci/mpr_2026/k260801a.pdf", "https://evil.test/k260801a.pdf")},
            {"policy": dict(BOJ_POLICY, schema_version=2, previous_rate=0.75, effective_from="2026-08-03")},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(yct_quality.QualityError):
                self.collect(**changes)

    def test_prior_confirmation_survives_news_rotation_but_rechecks_current_target(self):
        prior = self.collect()["confirmation"]
        no_news = self.HOME[self.HOME.index("<section"):]
        result = self.collect(home=no_news, prior_confirmation=prior)
        self.assertEqual(result["confirmation"], prior)
        with self.assertRaises(yct_quality.QualityError):
            self.collect(home=no_news.replace("1.0 percent", "1.25 percent"), prior_confirmation=prior)
        with self.assertRaises(yct_quality.QualityError):
            self.collect(home=no_news, prior_confirmation=dict(prior, source_sha256="b" * 64))


class RolloverTests(unittest.TestCase):
    MIDNIGHT = datetime(2026, 12, 31, 15, tzinfo=timezone.utc)
    PREVIOUS = build_snapshot.BOJ_STATEMENTS_URL_TEMPLATE % 2026
    CURRENT = build_snapshot.BOJ_STATEMENTS_URL_TEMPLATE % 2027
    PDF = CollectorTests.PDF
    POLICY = dict(BOJ_POLICY, data_as_of="2026-12-18",
                  source_url="https://www.boj.or.jp/en/mopo/mpmdeci/mpr_2026/k261218a.pdf",
                  source_sha256=hashlib.sha256(PDF).hexdigest())
    INDEX = '<a href="/en/mopo/mpmdeci/mpr_2026/k261218a.pdf">Statement on Monetary Policy</a>'
    DIRECTORY = f'<a href="{PREVIOUS}">Statements on Monetary Policy</a>'
    HOME = CollectorTests.HOME[CollectorTests.HOME.index("<section"):]

    def collect(self, now=MIDNIGHT, *, index=INDEX, current=None, directory=DIRECTORY,
                home=HOME, pdf=PDF, calendar=CALENDAR, policy=POLICY, prior=None):
        pages = {
            self.PREVIOUS: index,
            self.CURRENT: current if current is not None else build_snapshot.SourceError("http-404", "missing"),
            build_snapshot.BOJ_RELEASES_URL: directory,
            build_snapshot.BOJ_HOME_URL: home,
        }
        def fetch(url, **kwargs):
            page = pages[url]
            if isinstance(page, Exception):
                raise page
            return page
        with mock.patch.object(build_snapshot, "http_get_text", side_effect=fetch) as get, \
                mock.patch.object(build_snapshot, "http_get", return_value=pdf) as document:
            result = build_snapshot.fetch_boj_index(now=now, policy=policy, calendar=calendar,
                                                    prior_confirmation=prior)
            document.assert_called_once_with(result["statement_url"], client=mock.ANY)
            return result, [call.args[0] for call in get.call_args_list]

    def test_japan_midnight_does_not_invent_an_index_or_redate_the_decision(self):
        before, calls = self.collect(self.MIDNIGHT - timedelta(seconds=1))
        self.assertEqual(calls, [self.PREVIOUS])
        after, calls = self.collect()
        self.assertEqual(calls, [self.PREVIOUS, self.CURRENT, build_snapshot.BOJ_RELEASES_URL,
                                 build_snapshot.BOJ_HOME_URL])
        self.assertEqual(before, after)
        self.assertEqual(after["index_urls"], [self.PREVIOUS])
        self.assertEqual(after["latest_statement_date"], "2026-12-18")

    def test_only_the_unpublished_new_year_index_may_be_missing(self):
        error = build_snapshot.SourceError("http-404", "missing")
        for case in ({"index": error}, {"directory": error}, {"home": error},
                     {"current": build_snapshot.SourceError("http-503", "unavailable")}):
            with self.subTest(case=case), self.assertRaises(build_snapshot.SourceError):
                self.collect(**case)
        newer = '<a href="/en/mopo/mpmdeci/mpr_2027/k270101a.pdf">Statement on Monetary Policy</a>'
        for case in (
            {"current": ""}, {"current": self.INDEX}, {"directory": ""},
            {"directory": self.DIRECTORY * 2}, {"directory": self.DIRECTORY.replace("2026", "2027")},
            {"home": self.HOME.replace("1.0 percent", "1.5 percent")},
            {"home": self.HOME.replace("2026", "2027")}, {"home": newer + self.HOME},
            {"pdf": b"%PDF-altered"}, {"index": self.INDEX + self.INDEX.replace("261218", "261230")},
        ):
            with self.subTest(case=case), self.assertRaises(yct_quality.QualityError):
                self.collect(**case)

    def test_rollover_ends_at_decision_time_without_extra_grace(self):
        due = datetime(2027, 1, 22, 6, tzinfo=timezone.utc)
        self.collect(due - timedelta(seconds=1))
        with self.assertRaisesRegex(yct_quality.QualityError, "attendue"):
            self.collect(due)
        with self.assertRaisesRegex(yct_quality.QualityError, "changement de directive"):
            self.collect(due, current='<a href="/en/mopo/mpmdeci/mpr_2027/k270122a.pdf">'
                                      'Change in the Guideline for Money Market Operations</a>')

    def test_prior_confirmation_stays_pinned_until_new_index_appears(self):
        prior = dict(confirmation(), data_as_of="2026-12-18", source_url=self.POLICY["source_url"],
                     source_sha256=self.POLICY["source_sha256"])
        index = CollectorTests.INDEX + self.INDEX
        result, _ = self.collect(index=index, policy=BOJ_POLICY, prior=prior)
        self.assertEqual(result["confirmation"], prior)
        with self.assertRaisesRegex(yct_quality.QualityError, "empreinte"):
            self.collect(index=index, policy=BOJ_POLICY, prior=prior, pdf=b"%PDF-modified")


if __name__ == "__main__":
    unittest.main()
