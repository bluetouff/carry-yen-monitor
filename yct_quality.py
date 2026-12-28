#!/usr/bin/env python3
"""Contrats de qualite et calendriers officiels partages par YCT."""

import hashlib
import json
import math
import os
from copy import deepcopy
from datetime import date, datetime, time as clock_time, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CALENDAR_PATH = os.path.join(ROOT, "config", "source-calendars.json")
DEFAULT_BOJ_POLICY_PATH = os.path.join(ROOT, "config", "boj-policy.json")
CFTC_CONTRACT_CODE = "097741"
CONTRACT_NOTIONAL_YEN = 12_500_000
POSITION_WEEKS = 170
# Keep the existing horizon, not a fixed number of reports. A holiday
# observation may move to the preceding Friday (three reports in one week).
POSITION_LIMIT = 2 * POSITION_WEEKS + 2
FX_MIN_ROWS = 240
FX_MIN_SPAN_DAYS = 350
RISK_METHODOLOGY = {
    "risk_formula_version": "1.0.0",
    "weights": {
        "legacy_crowding": 0.45,
        "yen_appreciation_4w": 0.35,
        "rate_compression": 0.20,
    },
    "rate_differential_anchor": 5.25,
    "contract_notional_yen": CONTRACT_NOTIONAL_YEN,
    "calibration": "heuristic-not-backtested",
}
PRIMARY_SOURCE_URLS = {
    "cot": "https://publicreporting.cftc.gov/resource/6dca-aqww.json",
    "tff": "https://publicreporting.cftc.gov/resource/gpe5-46if.json",
    "fx": "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+JPY.EUR.SP00.A",
    "fx_archive": "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip",
    "fed_api": "https://api.stlouisfed.org/fred/series/observations",
    "fed_csv": "https://fred.stlouisfed.org/graph/fredgraph.csv",
    "boj_schedule": "https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm",
}


class QualityError(RuntimeError):
    """Erreur stable et classifiable, publiable par son code uniquement."""

    def __init__(self, code, message, *, date_details=None):
        super().__init__(message)
        self.code = code
        self.date_details = date_details or {}


def parse_date(value):
    return date.fromisoformat(str(value)[:10])


def parse_timestamp(value):
    return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def iso_timestamp(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_calendar(path=None):
    path = path or os.environ.get("SOURCE_CALENDAR_PATH") or DEFAULT_CALENDAR_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            calendar = json.load(handle)
    except Exception as exc:  # noqa: BLE001
        raise QualityError("calendar-unreadable", "calendrier officiel illisible") from exc
    if calendar.get("schema_version") != 1:
        raise QualityError("calendar-schema", "schema calendrier invalide")
    try:
        for name, date_key in (("cftc", "release_dates"), ("boj", "meeting_end_dates")):
            config = calendar[name]
            values = [parse_date(value) for value in config[date_key]]
            valid_through = parse_date(config["valid_through"])
            if not values or values != sorted(values) or len(values) != len(set(values)):
                raise ValueError("dates non triees, vides ou dupliquees")
            if values[-1] > valid_through:
                raise ValueError("date au-dela de valid_through")
            if not str(config["source_url"]).startswith("https://"):
                raise ValueError("URL source non HTTPS")
            ZoneInfo(config["timezone"])
        release_hour, release_minute = (
            int(part) for part in calendar["cftc"]["release_time"].split(":")
        )
        decision_hour, decision_minute = (
            int(part) for part in calendar["boj"]["decision_time"].split(":")
        )
        clock_time(release_hour, release_minute)
        clock_time(decision_hour, decision_minute)
        if int(calendar["cftc"]["grace_minutes"]) < 0:
            raise ValueError("grace CFTC negative")
        if int(calendar["boj"]["review_grace_hours"]) < 0:
            raise ValueError("grace BoJ negative")
        cfg = calendar["cftc"]
        release_dates = cfg["release_dates"]
        if cfg["semiweekly_from"] not in release_dates:
            raise ValueError("transition CFTC absente")
        transition = parse_date(cfg["semiweekly_from"])
        for release_value, report_value in cfg.get("report_date_overrides", {}).items():
            release_date = parse_date(release_value)
            report_date = parse_date(report_value)
            days = (0, 1) if release_date < transition else (0, 2, 4)
            if release_value not in release_dates or report_date.weekday() not in days:
                raise ValueError("override CFTC invalide")
            if not 1 <= (release_date - report_date).days <= 10:
                raise ValueError("ecart override CFTC invalide")
        reports = [_cftc_report_date(parse_date(value), cfg) for value in release_dates]
        if reports != sorted(set(reports)):
            raise ValueError("dates de releve CFTC non croissantes")
    except Exception as exc:  # noqa: BLE001
        raise QualityError("calendar-contract", "contrat calendrier invalide") from exc
    return calendar


def load_boj_policy(path=None):
    path = path or os.environ.get("BOJ_POLICY_PATH") or DEFAULT_BOJ_POLICY_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            policy = json.load(handle)
        if policy.get("schema_version") not in (1, 2):
            raise ValueError("schema")
        rate = float(policy["rate"])
        data_as_of = date.fromisoformat(policy["data_as_of"]).isoformat()
        source_url = str(policy["source_url"])
        source_sha256 = str(policy["source_sha256"])
        if not math.isfinite(rate) or not -1 <= rate <= 15:
            raise ValueError("rate")
        source = urlsplit(source_url)
        if source.scheme != "https" or source.netloc != "www.boj.or.jp" or source.query or source.fragment:
            raise ValueError("source_url")
        if len(source_sha256) != 64 or any(character not in "0123456789abcdef" for character in source_sha256):
            raise ValueError("source_sha256")
        transition = {}
        if policy["schema_version"] == 2:
            effective_from = date.fromisoformat(policy["effective_from"]).isoformat()
            previous_rate = float(policy["previous_rate"])
            if effective_from < data_as_of or not math.isfinite(previous_rate) or not -1 <= previous_rate <= 15:
                raise ValueError("effective_from/previous_rate")
            transition = {"effective_from": effective_from, "previous_rate": previous_rate}
    except Exception as exc:  # noqa: BLE001
        raise QualityError("boj-policy-contract", "configuration de politique BoJ invalide") from exc
    return {
        "schema_version": policy["schema_version"],
        "rate": rate,
        "data_as_of": data_as_of,
        "source_url": source_url,
        "source_sha256": source_sha256,
        **transition,
    }


def boj_rate_at(policy, now):
    """Apply a reviewed decision on its effective date in Japan, never on announcement."""
    local_date = now.astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat()
    if local_date < policy["data_as_of"]:
        raise QualityError("boj-future-decision", "decision BoJ encore future")
    if policy.get("effective_from") and local_date < policy["effective_from"]:
        return policy["previous_rate"]
    return policy["rate"]


def confirmed_boj_policy(reviewed, confirmation, now):
    """Confirm an unchanged reviewed target, never infer a new rate/effective date.

    The collector cross-checks the current official HTML guideline and the dated
    statement link. This is not a claim that the new PDF has been manually read.
    """
    try:
        if not isinstance(confirmation, dict) or set(confirmation) != {
            "mode", "rate", "data_as_of", "source_url", "source_sha256", "guideline_url",
        }:
            raise ValueError("shape")
        if confirmation["mode"] != "official-guideline-confirmed":
            raise ValueError("mode")
        rate = confirmation["rate"]
        if isinstance(rate, bool) or not isinstance(rate, (int, float)):
            raise ValueError("rate")
        if rate != reviewed["rate"] or rate != boj_rate_at(reviewed, now):
            raise ValueError("changed or pending rate")
        as_of = date.fromisoformat(confirmation["data_as_of"])
        if as_of.isoformat() != confirmation["data_as_of"]:
            raise ValueError("date")
        today = now.astimezone(ZoneInfo("Asia/Tokyo")).date()
        if not reviewed["data_as_of"] < as_of.isoformat() <= today.isoformat():
            raise ValueError("date range")
        expected_url = "https://www.boj.or.jp/en/mopo/mpmdeci/mpr_%d/k%sa.pdf" % (
            as_of.year, as_of.strftime("%y%m%d"),
        )
        if confirmation["source_url"] != expected_url:
            raise ValueError("statement URL")
        if confirmation["guideline_url"] != "https://www.boj.or.jp/en/index.htm":
            raise ValueError("guideline URL")
        digest = confirmation["source_sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("digest")
    except (KeyError, TypeError, ValueError, QualityError) as exc:
        raise QualityError("boj-confirmation", "confirmation primaire BoJ incoherente") from exc
    return {
        "schema_version": 1, "rate": float(rate), "data_as_of": as_of.isoformat(),
        "source_url": expected_url, "source_sha256": digest,
    }


def methodology_contract():
    """Retourne une copie pour eviter qu'un consommateur modifie le contrat global."""

    return deepcopy(RISK_METHODOLOGY)


def _cftc_report_date(release, cfg):
    override = cfg.get("report_date_overrides", {}).get(release.isoformat())
    if override:
        return parse_date(override)
    if release < parse_date(cfg["semiweekly_from"]):
        return release - timedelta(days=(release.weekday() - 1) % 7 or 7)
    if release.weekday() not in (2, 4):
        raise ValueError("publication CFTC decalee sans date de releve")
    return release - timedelta(days=2)


def expected_cftc_report_date(now, calendar, *, with_grace=True):
    cfg = calendar.get("cftc", {})
    zone = ZoneInfo(cfg.get("timezone", "America/New_York"))
    if now.astimezone(zone).date() > parse_date(cfg.get("valid_through")):
        raise QualityError("cftc-calendar-expired", "calendrier CFTC arrive a expiration")
    hour, minute = (int(part) for part in cfg.get("release_time", "15:30").split(":"))
    grace = timedelta(minutes=int(cfg.get("grace_minutes", 90)) if with_grace else 0)
    eligible = []
    for raw_date in cfg.get("release_dates", []):
        release_date = parse_date(raw_date)
        release_at = datetime.combine(release_date, clock_time(hour, minute), zone)
        if now >= release_at.astimezone(timezone.utc) + grace:
            eligible.append(release_date)
    if not eligible:
        raise QualityError("cftc-calendar-empty", "aucune publication CFTC applicable")
    return _cftc_report_date(max(eligible), cfg)


def position_window_start(latest):
    return latest - timedelta(weeks=POSITION_WEEKS - 1, days=latest.weekday())


def _easter_sunday(year):
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def is_target_business_day(value):
    if value.weekday() >= 5:
        return False
    easter = _easter_sunday(value.year)
    closed = {
        date(value.year, 1, 1),
        easter - timedelta(days=2),
        easter + timedelta(days=1),
        date(value.year, 5, 1),
        date(value.year, 12, 25),
        date(value.year, 12, 26),
    }
    return value not in closed


def expected_ecb_reference_date(now):
    local = now.astimezone(ZoneInfo("Europe/Paris"))
    candidate = local.date()
    if not (is_target_business_day(candidate) and local.time() >= clock_time(17, 0)):
        candidate -= timedelta(days=1)
    while not is_target_business_day(candidate):
        candidate -= timedelta(days=1)
    return candidate


def boj_config_state(data_as_of, now, calendar):
    cfg = calendar.get("boj", {})
    as_of = parse_date(data_as_of)
    meetings = sorted(parse_date(value) for value in cfg.get("meeting_end_dates", []))
    valid_through = parse_date(cfg.get("valid_through"))
    zone = ZoneInfo(cfg.get("timezone", "Asia/Tokyo"))
    local_today = now.astimezone(zone).date()
    if as_of > local_today or as_of > valid_through:
        return "stale-config", None
    next_meeting = next((value for value in meetings if value > as_of), None)
    if next_meeting is None:
        if local_today > valid_through:
            return "stale-config", None
        return "verified-config", None
    hour, minute = (int(part) for part in cfg.get("decision_time", "15:00").split(":"))
    deadline = datetime.combine(next_meeting, clock_time(hour, minute), zone)
    deadline += timedelta(hours=int(cfg.get("review_grace_hours", 24)))
    status = "verified-config" if now <= deadline.astimezone(timezone.utc) else "stale-config"
    return status, next_meeting.isoformat()


def content_sha256(value):
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def validate_position_rows(rows, now, calendar, label="CFTC"):
    if not isinstance(rows, list) or not 1 <= len(rows) <= POSITION_LIMIT:
        raise QualityError("position-row-count", "%s : nombre de lignes invalide" % label)
    dates = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise QualityError("position-row-shape", "%s : ligne %d invalide" % (label, index))
        try:
            row_date = parse_date(row["d"])
            long_count = int(row["long"])
            short_count = int(row["short"])
            net = int(row["net"])
            oi = int(row["oi"])
        except Exception as exc:  # noqa: BLE001
            raise QualityError("position-row-shape", "%s : ligne %d incomplete" % (label, index)) from exc
        if min(long_count, short_count, oi) < 0:
            raise QualityError("position-negative", "%s : position negative" % label)
        if net != long_count - short_count:
            raise QualityError("position-net", "%s : net incoherent" % label)
        if max(long_count, short_count, abs(net)) > oi:
            raise QualityError("position-open-interest", "%s : position superieure a l'open interest" % label)
        dates.append(row_date)
    if dates != sorted(dates) or len(dates) != len(set(dates)):
        raise QualityError("position-dates", "%s : dates non triees ou dupliquees" % label)
    expected = expected_cftc_report_date(now, calendar)
    released = expected_cftc_report_date(now, calendar, with_grace=False)
    details = {"observed_as_of": dates[-1].isoformat(), "expected_as_of": expected.isoformat(),
               "released_as_of": released.isoformat()}
    # Grace tolerates the previous release while the API catches up. It must
    # never reject the new report once its official release time has passed.
    if dates[-1] not in {expected, released}:
        raise QualityError(
            "position-ahead" if dates[-1] > released else "position-stale",
            "%s : derniere observation %s, %s attendue" % (label, dates[-1], expected),
            date_details=details,
        )

    cfg = calendar["cftc"]
    transition = parse_date(cfg["semiweekly_from"])
    first = _cftc_report_date(transition, cfg)
    start = position_window_start(dates[-1])
    weekly = [value for value in dates if value < first]
    # One report per calendar week before the cutover, including holiday Mondays.
    weeks = [value - timedelta(days=value.weekday()) for value in weekly]
    stop = min(first, dates[-1] + timedelta(days=1))
    if any(value.weekday() not in (0, 1) for value in weekly) or weeks != [
        start + timedelta(days=i) for i in range(0, (stop - start).days, 7)
    ]:
        raise QualityError("position-week-gap", "%s : historique hebdomadaire incomplet" % label)
    # Afterwards a gap in days is not enough to distinguish a holiday from
    # a missing report. Check every scheduled observation in the window.
    scheduled = [_cftc_report_date(parse_date(day), cfg) for day in cfg["release_dates"]
                 if day >= cfg["semiweekly_from"]]
    if dates[len(weekly):] != [d for d in scheduled if start <= d <= dates[-1]]:
        raise QualityError("position-schedule", "%s : historique CFTC hors calendrier" % label,
                           date_details=details)


def validate_fx_rows(rows, now):
    if not isinstance(rows, list) or len(rows) < FX_MIN_ROWS:
        raise QualityError("fx-row-count", "BCE : historique incomplet")
    dates = []
    previous = None
    max_change = 0.0
    for index, row in enumerate(rows):
        try:
            row_date = parse_date(row["d"])
            value = float(row["v"])
        except Exception as exc:  # noqa: BLE001
            raise QualityError("fx-row-shape", "BCE : ligne %d invalide" % index) from exc
        if not math.isfinite(value) or not 40 <= value <= 300:
            raise QualityError("fx-range", "BCE : USD/JPY hors plage")
        if previous:
            max_change = max(max_change, abs(value / previous - 1.0) * 100.0)
        previous = value
        dates.append(row_date)
    if dates != sorted(dates) or len(dates) != len(set(dates)):
        raise QualityError("fx-dates", "BCE : dates non triees ou dupliquees")
    if (dates[-1] - dates[0]).days < FX_MIN_SPAN_DAYS:
        raise QualityError("fx-history", "BCE : historique inferieur a douze mois")
    expected = expected_ecb_reference_date(now)
    latest = dates[-1]
    local_today = now.astimezone(ZoneInfo("Europe/Paris")).date()
    date_details = {"observed_as_of": latest.isoformat(), "expected_as_of": expected.isoformat()}
    # The ECB publishes *around* 16:00, sometimes a few minutes earlier. The
    # 17:00 grace deadline is a lower freshness bound, not an exact date to
    # match: an already published same-day reference must remain admissible.
    if latest > local_today:
        raise QualityError("fx-future", "BCE : reference future", date_details=date_details)
    if not is_target_business_day(latest):
        raise QualityError("fx-report-day", "BCE : reference hors jour TARGET", date_details=date_details)
    if latest < expected:
        raise QualityError("fx-stale", "BCE : derniere reference %s, %s attendue" % (latest, expected),
                           date_details=date_details)
    if max_change > 15:
        raise QualityError("fx-jump", "BCE : variation quotidienne aberrante")
    return round(max_change, 4)


def detect_revisions(previous, current, fields, recent_days):
    if not isinstance(previous, list) or not previous or not current:
        return [], []
    old = {row.get("d"): row for row in previous if isinstance(row, dict) and row.get("d")}
    revised = []
    for row in current:
        prior = old.get(row.get("d"))
        if prior and any(prior.get(field) != row.get(field) for field in fields):
            revised.append(row["d"])
    cutoff = parse_date(current[-1]["d"]) - timedelta(days=recent_days)
    historical = [value for value in revised if parse_date(value) < cutoff]
    return revised, historical


def snapshot_fingerprint(data):
    keys = ("schema_version", "rates", "fx", "cot", "tff", "spot", "methodology", "data_as_of")
    provenance_fields = (
        "status", "provider", "dataset", "data_as_of", "source_url", "schedule_url",
        "policy_index_url", "content_sha256", "revised_dates", "next_review_due",
        "verification_mode", "reviewed_policy_as_of", "policy_confirmation",
    )
    sources = data.get("sources", {}) if isinstance(data.get("sources"), dict) else {}
    provenance = {
        key: {field: meta.get(field) for field in provenance_fields if field in meta}
        for key, meta in sources.items() if isinstance(meta, dict)
    }
    payload = {key: data.get(key) for key in keys}
    payload["provenance"] = provenance
    return content_sha256(payload)
