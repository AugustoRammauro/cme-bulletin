"""
Checks on the parts that have to behave correctly on an unattended run.

Run with:  python -m pytest test_pipeline.py -q
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import pathlib
import types

import pytest

import cme_bulletin as cb
import run_daily

PDF_DIR = pathlib.Path(__file__).parent / "samples"
PATHS = {k: PDF_DIR / f"{v}.pdf" for k, v in cb.SECTIONS.items()}
have_samples = all(p.exists() for p in PATHS.values())
needs_samples = pytest.mark.skipif(not have_samples, reason="sample PDFs absent")

# Values read by eye from the FINAL bulletin of Tue 25 Aug 2026.
EXPECTED = {
    "CL": dict(contract="OCT26", volume=757_809, oi=1_906_740, oi_chg=-3_644,
               settle=82.36,     chg=-2.65),
    "GC": dict(contract="DEC26", volume=210_909, oi=427_957,   oi_chg=+1_269,
               settle=4694.50,   chg=-3.30),
    "SI": dict(contract="DEC26", volume=85_355,  oi=113_801,   oi_chg=-1_722,
               settle=69.470,    chg=+0.089),
    "ES": dict(contract="SEP26", volume=1_002_413, oi=2_045_669, oi_chg=+5_533,
               settle=7692.00,   chg=+22.25),
    "NQ": dict(contract="SEP26", volume=487_902, oi=301_987,   oi_chg=-448,
               settle=29276.75,  chg=+171.00),
    "YM": dict(contract="SEP26", volume=53_574,  oi=88_454,    oi_chg=-529,
               settle=53645.00,  chg=+156.00),
}


# ---------------------------------------------------------------- parsing ---

@needs_samples
@pytest.mark.parametrize("ticker", sorted(EXPECTED))
def test_matches_the_printed_bulletin(ticker):
    rows = {r.instrument: r for r in cb.extract(PATHS)}
    got, want = rows[ticker], EXPECTED[ticker]
    assert got.contract == want["contract"]
    assert got.volume_total == want["volume"]
    assert got.oi_total == want["oi"]
    assert got.oi_change == want["oi_chg"]
    assert got.settlement == pytest.approx(want["settle"])
    assert got.settlement_change == pytest.approx(want["chg"])


@needs_samples
def test_nq_settlement_survives_the_column_overflow():
    """NQ's 29276.75 is typeset as '29276.7' plus a '5' on the next line."""
    rows = {r.instrument: r for r in cb.extract(PATHS)}
    assert rows["NQ"].settlement == pytest.approx(29276.75)


@needs_samples
def test_point_change_without_a_decimal_point_is_rescaled():
    """Section 11 prints ES's +22.25 as '2225'. Rescaling must undo that."""
    rows = {r.instrument: r for r in cb.extract(PATHS)}
    for t, prior in (("ES", 7669.75), ("NQ", 29105.75), ("YM", 53489.00)):
        r = rows[t]
        assert r.settlement - r.settlement_change == pytest.approx(prior)


def test_sign_glued_to_its_number_is_split():
    assert cb._split_sign("2045669+") == ["2045669", "+"]
    assert cb._split_sign("301987-") == ["301987", "-"]
    assert cb._split_sign("53645.00") == ["53645.00"]


def test_flagged_prices_parse():
    assert cb._num("7905.00B") == 7905.0
    assert cb._num("#3852.00") == 3852.0
    assert cb._num("*3828.30A") == 3828.30
    assert cb._num("----") is None
    assert cb._num("UNCH") == 0.0


# ----------------------------------------------------------- FINAL gating ---

@needs_samples
def test_preliminary_bulletin_is_refused(monkeypatch):
    """A PRELIMINARY header must never produce a row."""
    real = cb.read_header
    monkeypatch.setattr(cb, "read_header",
                        lambda pdf: (False, real(pdf)[1]))
    with pytest.raises(cb.BulletinError, match="not FINAL"):
        cb.extract(PATHS, require_final=True)


@needs_samples
def test_sections_must_agree_on_the_trade_date(monkeypatch):
    """A cached copy of one section from another day must be caught."""
    real = cb.read_header
    seen = {"n": 0}

    def fake(pdf):
        final, day = real(pdf)
        seen["n"] += 1
        if seen["n"] == 2:                      # one section lags a day
            day = day - dt.timedelta(days=1)
        return final, day

    monkeypatch.setattr(cb, "read_header", fake)
    with pytest.raises(cb.BulletinError, match="disagree on trade date"):
        cb.extract(PATHS, require_final=True)


# --------------------------------------------------------------- guards ----

def test_stale_bulletin_is_refused(monkeypatch, capsys):
    """A FINAL file from three weeks ago must not be written as today's row."""
    old = dt.date.today() - dt.timedelta(days=21)
    monkeypatch.setattr(run_daily.cb, "extract",
                        lambda *a, **k: [_row("CL", old)])
    monkeypatch.setattr(run_daily.sys, "argv",
                        ["run_daily.py", "--pdf-dir", "."])
    assert run_daily.main() == 1
    assert "stale" in capsys.readouterr().out.lower()


def test_clock_guard_blocks_early_runs():
    early = dt.datetime(2026, 8, 26, 9, 30, tzinfo=run_daily.CHICAGO)
    late = dt.datetime(2026, 8, 26, 10, 30, tzinfo=run_daily.CHICAGO)
    assert run_daily.before_release(early) is True
    assert run_daily.before_release(late) is False


# ---------------------------------------------------------- idempotency ----

def _row(ticker, day):
    return types.SimpleNamespace(
        instrument=ticker, trade_date=day, contract="OCT26",
        volume_total=1.0, oi_total=2.0, oi_change=3.0, settlement=4.0,
        settlement_change=0.5, settlement_pct=1.0, session_open=3.9,
        session_high=4.2, session_low=3.8, delta_rth=1.0, signal="Bullish")


@pytest.fixture
def history(tmp_path, monkeypatch):
    path = tmp_path / "history.csv"
    monkeypatch.setattr(run_daily, "HISTORY", path)
    return path


def _run(monkeypatch, rows):
    monkeypatch.setattr(run_daily.cb, "extract", lambda *a, **k: rows)
    monkeypatch.setattr(run_daily.sys, "argv",
                        ["run_daily.py", "--pdf-dir", "."])
    return run_daily.main()


def test_rows_are_written_with_a_header(history, monkeypatch):
    day = dt.date.today()
    assert _run(monkeypatch, [_row("CL", day), _row("GC", day)]) == 0
    lines = history.read_text().strip().splitlines()
    assert lines[0].startswith("Instrument,Date,")
    assert len(lines) == 3


def test_a_second_run_the_same_day_adds_nothing(history, monkeypatch):
    day = dt.date.today()
    _run(monkeypatch, [_row("CL", day)])
    first = history.read_text()
    _run(monkeypatch, [_row("CL", day)])            # the 10:30, 10:45, ... runs
    assert history.read_text() == first


def test_a_new_instrument_is_added_without_disturbing_the_rest(history, monkeypatch):
    day = dt.date.today()
    _run(monkeypatch, [_row("CL", day)])
    _run(monkeypatch, [_row("CL", day), _row("SI", day)])
    rows = list(csv.reader(history.read_text().splitlines()))[1:]
    assert sorted(r[0] for r in rows) == ["CL", "SI"]


def test_history_stays_in_date_order(history, monkeypatch):
    _run(monkeypatch, [_row("CL", dt.date.today())])
    _run(monkeypatch, [_row("CL", dt.date.today() - dt.timedelta(days=1))])
    rows = list(csv.reader(history.read_text().splitlines()))[1:]
    dates = [dt.datetime.strptime(r[1], "%d/%m/%Y").date() for r in rows]
    assert dates == sorted(dates)


def test_csv_has_no_thousands_separators(history, monkeypatch):
    """Commas inside numbers would break the CSV the sheet imports."""
    day = dt.date.today()
    row = _row("CL", day)
    row.volume_total, row.oi_total = 1_002_413.0, 2_045_669.0
    _run(monkeypatch, [row])
    body = history.read_text().splitlines()[1]
    assert "1002413" in body and "2045669" in body
    assert body.count(",") == len(run_daily.COLUMNS) - 1


# --------------------------------------------------------------- signal ----

@pytest.mark.parametrize("pct,oi,drth,expected", [
    (+1.20, +5000, +1.0, "Bullish"),    # price up, new longs, session agrees
    (-1.20, +5000, -1.0, "Bearish"),    # price down, new shorts
    (+1.20, -5000, +1.0, "Sideways"),   # rally on shrinking OI = covering
    (-1.20, -5000, -1.0, "Sideways"),   # break on shrinking OI = liquidation
    (+1.20,     0, +1.0, "Sideways"),   # no change in OI confirms nothing
    (+0.10, +5000, +0.1, "Sideways"),   # inside the quiet threshold
    (+1.20, +5000, -1.0, "Sideways"),   # gapped overnight, session disagreed
    # Above STRONG_PCT the price move stands on its own. This is today's CL:
    # down 3.12% on OI that fell 3,644 out of 1.9m, which is not a reason to
    # call a 3% collapse Sideways.
    (-3.12, -3644, -3.14, "Bearish"),
    (+2.00, -5000, +1.5, "Bullish"),
    # ...but Delta RTH still vetoes, however big the move.
    (-3.12, -3644, +0.50, "Sideways"),
])
def test_signal_rules(pct, oi, drth, expected):
    assert cb.signal(pct, oi, drth) == expected


@pytest.mark.parametrize("pct,oi,drth,expected", [
    # A missing input the rule needs means no verdict, NOT "Sideways".
    # This is the December 2026 ES case: open interest went missing to a
    # parsing fault and the rule published Sideways on days that were
    # actually Bearish on open interest up 170,000.
    (-0.90,  None, -1.0, ""),           # OI needed at this size, absent
    (+0.90,  None, +1.0, ""),
    (None,  +5000, +1.0, ""),           # no settlement: no direction at all
    (-0.90, +5000, None, ""),           # the session veto cannot be applied
    (None,   None, None, ""),

    # ...but an input the rule does not consult may be absent freely.
    (+0.10,  None, None, "Sideways"),   # inside quiet: decided on price alone
    (-3.12,  None, -3.1, "Bearish"),    # above strong: OI is exempt anyway
    (+2.00,  None, +1.5, "Bullish"),
])
def test_signal_is_blank_when_it_cannot_be_evaluated(pct, oi, drth, expected):
    assert cb.signal(pct, oi, drth) == expected


# ------------------------------------------------------- spreadsheet safety --

@pytest.mark.parametrize("inst,month,expected", [
    ("CL", "OCT26", "CL OCT26"),
    ("ES", "SEP26", "ES SEP26"),
    ("GC", "DEC26", "GC DEC26"),
    ("SI", "MAR27", "SI MAR27"),
])
def test_contract_code(inst, month, expected):
    assert cb.contract_code(inst, month) == expected


def test_no_csv_value_can_be_read_as_a_date_by_a_spreadsheet(history, monkeypatch):
    """
    'OCT26' in a CSV is silently parsed as 1 Oct 2026 and stored as the serial
    46321, which is how the contract month arrived in the sheet as a number.
    Only the Date column may look like a date.
    """
    import re as _re
    day = dt.date.today()
    _run(monkeypatch, [_row("CL", day)])
    rows = list(csv.reader(history.read_text().splitlines()))
    date_col = run_daily.COLUMNS.index("Date")
    # Only a bare month name triggers the coercion. 'GC DEC26' is safe because
    # the instrument prefix stops it looking like a date; 'DEC26' is not.
    months = "|".join(cb.MONTH_CODES)
    monthish = _re.compile(rf"^({months})-?\d{{2}}$", _re.IGNORECASE)
    for row in rows[1:]:
        for i, cell in enumerate(row):
            if i == date_col:
                continue
            assert not monthish.match(cell), f"{cell!r} in {run_daily.COLUMNS[i]!r}"


def test_percent_columns_are_fractions(history, monkeypatch):
    """
    A spreadsheet's Percent format multiplies by 100. So 3.12% must be stored
    as 0.0312, not 3.12 - the latter renders as 312%.
    """
    row = _row("CL", dt.date.today())
    row.settlement_pct, row.delta_rth = -3.12, 0.29   # percent units in the Row
    _run(monkeypatch, [row])
    rows = list(csv.reader(history.read_text().splitlines()))
    cells = rows[1]
    for col, want in (("Settlement % Chg", -0.0312), ("Delta RTH", 0.0029)):
        got = float(cells[run_daily.COLUMNS.index(col)])
        assert got == pytest.approx(want), col
        assert abs(got) < 1, f"{col} looks like percent units, not a fraction"


# ------------------------------------------------------------- polling ------

def test_run_polls_until_the_bulletin_goes_final(history, monkeypatch):
    """
    GitHub drops scheduled ticks, so a run that fires must keep trying rather
    than checking once and giving up.
    """
    calls = {"n": 0}
    day = dt.date.today()

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] < 3:                      # still PRELIMINARY
            raise cb.BulletinError("energy: bulletin is not FINAL yet")
        return [_row("CL", day)]

    monkeypatch.setattr(run_daily.cb, "extract", flaky)
    monkeypatch.setattr(run_daily.fetch, "fetch_all", lambda *a, **k: {})
    monkeypatch.setattr(run_daily, "catch_up", lambda seen: [])
    monkeypatch.setattr(run_daily, "before_release", lambda now=None: False)
    monkeypatch.setattr(run_daily.time, "sleep", lambda s: None)
    monkeypatch.setattr(run_daily.sys, "argv",
                        ["run_daily.py", "--wait-minutes", "25"])
    assert run_daily.main() == 0
    assert calls["n"] == 3, "should have retried until FINAL"
    assert "CL" in history.read_text()


def test_run_gives_up_cleanly_when_the_budget_runs_out(history, monkeypatch):
    """Never final within the window is a quiet exit 0, not a failure."""
    monkeypatch.setattr(run_daily.cb, "extract",
                        lambda *a, **k: (_ for _ in ()).throw(
                            cb.BulletinError("energy: bulletin is not FINAL yet")))
    monkeypatch.setattr(run_daily.fetch, "fetch_all", lambda *a, **k: {})
    monkeypatch.setattr(run_daily, "catch_up", lambda seen: [])
    monkeypatch.setattr(run_daily, "before_release", lambda now=None: False)
    monkeypatch.setattr(run_daily.time, "sleep", lambda s: None)
    monkeypatch.setattr(run_daily.sys, "argv",
                        ["run_daily.py", "--wait-minutes", "0"])
    assert run_daily.main() == 0
    assert not history.exists()


# ------------------------------------------------------------ high / low ----

@needs_samples
def test_session_high_and_low_are_parsed():
    """
    Sections 61/62 print high and low in ONE column split by a slash with no
    leading space ('85.84 /80.23'); Section 11 gives them separate columns.
    Both shapes must yield the same two numbers.
    """
    rows = {r.instrument: r for r in cb.extract(PATHS)}
    expected = {"CL": (85.84, 80.23),     "GC": (4755.00, 4659.50),
                "SI": (70.770, 68.180),   "ES": (7714.00, 7660.25),
                "NQ": (29425.75, 29017.00), "YM": (53797.00, 53426.00)}
    for t, (hi, lo) in expected.items():
        assert rows[t].session_high == pytest.approx(hi), t
        assert rows[t].session_low == pytest.approx(lo), t


@needs_samples
def test_high_low_bracket_the_settlement():
    """A sanity invariant: settlement cannot sit outside the day's range."""
    for r in cb.extract(PATHS):
        assert r.session_low <= r.settlement <= r.session_high, r.instrument


def test_highlow_splitter_handles_both_layouts():
    assert cb._high_low({"highlow": ["85.84", "/80.23"]}) == (85.84, 80.23)
    assert cb._high_low({"highlow": ["4632.00", "/4626.20"]}) == (4632.0, 4626.2)
    assert cb._high_low({"highlow": ["70.980B/69.120A"]}) == (70.98, 69.12)
    assert cb._high_low({"highlow": ["----"]}) == (None, None)
    assert cb._high_low({"high": ["7714.00"], "low": ["7660.25"]}) == (7714.0, 7660.25)


def test_legacy_rows_are_padded_to_the_new_width(history, monkeypatch):
    """
    history.csv has 222 rows written before Session High/Low existed. They
    must be padded, not left ragged, and must still match for de-duplication.
    """
    old_cols = run_daily.COLUMNS[:-2]
    history.write_text(",".join(old_cols) + "\n"
                       + "CL,15/10/2026,600000,1800000,100,99.5,-0.5,"
                         "-0.005,-0.004,Bearish,CL DEC26,100.0\n")
    rows, seen = run_daily.read_history()
    assert len(rows[0]) == len(run_daily.COLUMNS)
    assert rows[0][-2:] == ["", ""]
    assert ("CL", "15/10/2026") in seen


# ------------------------------------------------------------- self-heal ----

import urllib.error

import cme_web


FAKE_VOL = {"totals": {"globex": "154,427", "atClose": "396,810", "change": "-4,115"},
            "monthData": [{"month": "DEC 2026", "atClose": "396,810"},
                          {"month": "FEB 2027", "atClose": "12,004"}]}
FAKE_SETTLE = [{"month": "DEC 26", "open": "4032.8", "high": "4081.0",
                "low": "4025.5", "settle": "4074.6", "change": "+36.2"},
               {"month": "FEB 27", "open": "4050.0", "settle": "4099.0",
                "change": "+36.0"}]


def test_web_row_matches_the_bulletin_format():
    """A self-healed row must be indistinguishable in shape from a bulletin row."""
    row, why = cme_web.build_row("GC", dt.date(2026, 10, 27), FAKE_VOL, FAKE_SETTLE)
    assert why is None
    assert len(row) == len(run_daily.COLUMNS)
    d = dict(zip(run_daily.COLUMNS, row))
    assert d["Instrument"] == "GC"
    assert d["Date"] == "27/10/2026"
    assert d["Volume (total)"] == "154427"
    assert d["Open Interest (total)"] == "396810"
    assert d["Settlement Price"] == "4074.6"
    assert d["Contract"] == "GC DEC26"            # NinjaTrader notation
    assert d["Session High"] == "4081"
    assert d["Session Low"] == "4025.5"
    assert d["Source"] == "cme-web"
    # percentages as fractions, same as the bulletin path
    assert float(d["Settlement % Chg"]) == pytest.approx(36.2 / (4074.6 - 36.2), abs=1e-6)


def test_web_row_picks_the_highest_open_interest_contract():
    """Same contract rule as the bulletin, not simply the front month."""
    row, _ = cme_web.build_row("GC", dt.date(2026, 10, 27), FAKE_VOL, FAKE_SETTLE)
    assert dict(zip(run_daily.COLUMNS, row))["Contract"] == "GC DEC26"


def test_web_row_survives_missing_high_low():
    """Field names for the range are unverified; absence must not break the row."""
    settle = [dict(FAKE_SETTLE[0])]
    del settle[0]["high"]
    del settle[0]["low"]
    row, why = cme_web.build_row("GC", dt.date(2026, 10, 27), FAKE_VOL, settle)
    assert why is None
    d = dict(zip(run_daily.COLUMNS, row))
    assert d["Session High"] == "" and d["Session Low"] == ""
    assert d["Settlement Price"] == "4074.6"      # the rest still lands


def test_web_row_refuses_a_day_with_no_settlements():
    row, why = cme_web.build_row("GC", dt.date(2026, 10, 27), FAKE_VOL, [])
    assert row is None and "settlement" in why


def test_trade_days_back_skips_weekends():
    got = cme_web.trade_days_back(dt.date(2026, 10, 29), 5, skip_latest=False)
    assert [f"{d:%a %d}" for d in got] == ["Thu 22", "Fri 23", "Mon 26",
                                           "Tue 27", "Wed 28"]


def test_repair_window_leaves_the_newest_day_to_the_bulletin():
    """
    On 30 Oct the newest trade day is Thu 29. The bulletin publishes it
    today, and the bulletin's open interest is the authoritative one, so
    the repair pass must not claim it first.
    """
    got = cme_web.trade_days_back(dt.date(2026, 10, 30), 5)
    assert [f"{d:%a %d}" for d in got] == ["Thu 22", "Fri 23", "Mon 26",
                                           "Tue 27", "Wed 28"]
    assert dt.date(2026, 10, 29) not in got


def test_a_day_the_bulletin_missed_is_repaired_the_next_day():
    """Skipping the newest day must defer the repair, not cancel it."""
    assert dt.date(2026, 10, 29) in cme_web.trade_days_back(dt.date(2026, 11, 2), 5)


def test_catch_up_identifies_only_real_gaps(monkeypatch):
    """Days already recorded must not be re-fetched."""
    window = cme_web.trade_days_back(dt.date(2026, 10, 29), 5)
    seen = {(i, f"{d:%d/%m/%Y}") for i in cb.INSTRUMENTS for d in window}
    seen -= {("GC", f"{window[0]:%d/%m/%Y}")}        # one hole
    asked = {}

    def fake_fetch(missing, client=None):
        asked.update(missing)
        return [], [], types.SimpleNamespace(seen_settlement_keys=None)

    monkeypatch.setattr(run_daily.cme_web, "fetch_missing", fake_fetch)
    monkeypatch.setattr(run_daily.dt, "datetime", _FrozenNow)
    run_daily.catch_up(seen)
    assert list(asked) == ["GC"]
    assert asked["GC"] == [window[0]]


class _FrozenNow(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return dt.datetime(2026, 10, 29, 12, 0, tzinfo=tz)


def test_catch_up_never_raises(monkeypatch):
    """A broken repair must not cost the day's real row."""
    def boom(*a, **k):
        raise RuntimeError("CME refused")
    monkeypatch.setattr(run_daily.cme_web, "fetch_missing", boom)
    monkeypatch.setattr(run_daily.dt, "datetime", _FrozenNow)
    assert run_daily.catch_up(set()) == []


# ---------------------------------------------- warming CME's web endpoints --

class _FakeResponse:
    headers = {}
    def __init__(self, body=b"<html></html>"): self._b = body
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): pass


def _client(monkeypatch, behaviour):
    """A Cme whose network layer is `behaviour(url, headers)`."""
    c = cme_web.Cme()
    sent = []
    def opener_open(req, timeout=None):
        hdrs = {k.title(): v for k, v in req.header_items()}
        sent.append((req.full_url, hdrs))
        return behaviour(req.full_url, hdrs)
    monkeypatch.setattr(c.opener, "open", opener_open)
    monkeypatch.setattr(cme_web.time, "sleep", lambda s: None)
    return c, sent


def test_warm_sends_a_complete_browser_header_set(monkeypatch):
    """
    The 403 that broke the first live run came from an abbreviated header
    set on the warm-up page. Akamai judges the whole request shape.
    """
    c, sent = _client(monkeypatch, lambda u, h: _FakeResponse())
    c.warm("/markets/metals/precious/gold")
    _, hdrs = sent[0]
    for required in ("User-Agent", "Accept", "Accept-Language", "Referer",
                     "Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site",
                     "Upgrade-Insecure-Requests"):
        assert required in hdrs, required
    assert hdrs["Sec-Fetch-Dest"] == "document"       # a navigation, not an XHR


def test_warm_falls_back_to_another_browser_profile(monkeypatch):
    """One profile being refused must not end the attempt."""
    def behaviour(url, hdrs):
        if "Chrome/" in hdrs["User-Agent"] and "Firefox" not in hdrs["User-Agent"]:
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        return _FakeResponse()
    c, sent = _client(monkeypatch, behaviour)
    profile = c.warm("/markets/metals/precious/gold")
    assert "Firefox" in profile["User-Agent"]
    assert any("warmed via firefox" in line for line in c.warm_log)


def test_warm_refused_everywhere_raises_a_named_error(monkeypatch):
    """
    Previously this escaped as a bare 'HTTP Error 403: Forbidden' from
    outside the retry loop, which said nothing about which URL failed.
    """
    def behaviour(url, hdrs):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
    c, _ = _client(monkeypatch, behaviour)
    with pytest.raises(cme_web.WebError) as e:
        c.warm("/markets/metals/precious/gold")
    msg = str(e.value)
    assert "settlements.html" in msg                  # names the URL
    assert msg.count("HTTP 403") == 3                 # and every profile tried


def test_json_warms_first_and_reuses_the_cookie(monkeypatch):
    """The warm-up happens once per page, not once per request."""
    def behaviour(url, hdrs):
        if url.endswith(".settlements.html") or url.endswith(".html"):
            return _FakeResponse()
        return _FakeResponse(b'{"settlements": []}')
    c, sent = _client(monkeypatch, behaviour)
    page = "/markets/metals/precious/gold"
    c.json("/CmeWS/mvc/x", page)
    c.json("/CmeWS/mvc/y", page)
    warms = [u for u, _ in sent if u.endswith(".settlements.html")]
    assert len(warms) == 1, "warmed more than once"
    xhr = [h for u, h in sent if "/CmeWS/" in u][0]
    assert xhr["Sec-Fetch-Dest"] == "empty"           # XHR, not a navigation
    assert xhr["X-Requested-With"] == "XMLHttpRequest"


def test_json_failure_is_retried_not_escaped(monkeypatch):
    """A refused XHR must be retried, then reported as a WebError."""
    calls = {"n": 0}
    def behaviour(url, hdrs):
        if url.endswith(".html"):
            return _FakeResponse()
        calls["n"] += 1
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
    c, _ = _client(monkeypatch, behaviour)
    with pytest.raises(cme_web.WebError):
        c.json("/CmeWS/mvc/x", "/markets/metals/precious/gold")
    assert calls["n"] == 3, "should have retried three times"


def test_total_row_in_volume_data_is_ignored():
    """
    CME mixes a 'Total' summary row in with the contract months. Unfiltered
    it wins the max() and then explodes on month.split().
    """
    vol = {"totals": {"globex": "100", "atClose": "900", "change": "1"},
           "monthData": [{"month": "DEC 2026", "atClose": "500"},
                         {"month": "Total", "atClose": "999999"}]}
    row, why = cme_web.build_row("GC", dt.date(2026, 10, 22), vol, FAKE_SETTLE)
    assert why is None
    assert dict(zip(run_daily.COLUMNS, row))["Contract"] == "GC DEC26"


def test_a_malformed_day_does_not_abort_the_whole_repair(monkeypatch):
    """One bad day must not cost the other days in the window."""
    class FakeClient:
        seen_settlement_keys = None
        def volume(self, pid, page, day):
            return {"tradeDate": f"{day:%Y%m%d}",
                    "totals": {"globex": "1"}, "monthData": [{"month": 42}]}
        def settlements(self, pid, page, day):
            return {"reportType": "Final", "tradeDate": f"{day:%m/%d/%Y}",
                    "settlements": FAKE_SETTLE}
    rows, problems, _ = cme_web.fetch_missing(
        {"GC": [dt.date(2026, 10, 22)], "SI": [dt.date(2026, 10, 22)]},
        client=FakeClient())
    assert rows == []
    assert len(problems) == 2            # reported, not raised


def test_a_run_too_early_for_the_bulletin_still_repairs_gaps(history, monkeypatch):
    """
    In winter the first ticks of the day fall before 10:15 CT and exhaust
    their budget waiting. Returning there would skip the repair pass
    entirely - exactly the runs best placed to notice an older gap.
    """
    called = {"catch_up": False}
    def spy(seen):
        called["catch_up"] = True
        return []
    monkeypatch.setattr(run_daily, "before_release", lambda now=None: True)
    monkeypatch.setattr(run_daily, "catch_up", spy)
    monkeypatch.setattr(run_daily.time, "sleep", lambda s: None)
    monkeypatch.setattr(run_daily.sys, "argv",
                        ["run_daily.py", "--wait-minutes", "0"])
    assert run_daily.main() == 0
    assert called["catch_up"], "repair pass was skipped on an early run"


# -------------------------------------------------- FINAL on the web path ---

def test_web_path_refuses_preliminary_settlements():
    """
    The bulletin path has always required FINAL. The repair path must too,
    or a preliminary settlement gets recorded permanently.
    """
    assert cme_web.check_final(
        {"reportType": "Final", "tradeDate": "10/29/2026"},
        dt.date(2026, 10, 29)) is None
    why = cme_web.check_final(
        {"reportType": "Preliminary", "tradeDate": "10/29/2026"},
        dt.date(2026, 10, 29))
    assert why and "not FINAL" in why


def test_web_path_refuses_an_unlabelled_response():
    why = cme_web.check_final({"tradeDate": "10/29/2026"}, dt.date(2026, 10, 29))
    assert why and "unlabelled" in why


def test_web_path_refuses_the_wrong_trade_date():
    """A cached or shifted answer must not be filed under the day we asked for."""
    why = cme_web.check_final(
        {"reportType": "Final", "tradeDate": "10/28/2026"},
        dt.date(2026, 10, 29))
    assert why and "not 29/10/2026" in why


def test_preliminary_day_is_skipped_not_written(monkeypatch):
    class FakeClient:
        seen_settlement_keys = None
        def volume(self, pid, page, day):
            return {"tradeDate": f"{day:%Y%m%d}", "totals": {"globex": "1",
                    "atClose": "2", "change": "3"},
                    "monthData": [{"month": "DEC 2026", "atClose": "2"}]}
        def settlements(self, pid, page, day):
            return {"reportType": "Preliminary", "tradeDate": f"{day:%m/%d/%Y}",
                    "settlements": FAKE_SETTLE}
    rows, problems, _ = cme_web.fetch_missing(
        {"GC": [dt.date(2026, 10, 23)]}, client=FakeClient())
    assert rows == []
    assert "not FINAL" in problems[0]


def test_final_day_is_written(monkeypatch):
    class FakeClient:
        seen_settlement_keys = None
        def volume(self, pid, page, day):
            return {"tradeDate": f"{day:%Y%m%d}", "totals": {"globex": "100",
                    "atClose": "900", "change": "5"},
                    "monthData": [{"month": "DEC 2026", "atClose": "900"}]}
        def settlements(self, pid, page, day):
            return {"reportType": "Final", "tradeDate": f"{day:%m/%d/%Y}",
                    "settlements": FAKE_SETTLE}
    rows, problems, _ = cme_web.fetch_missing(
        {"GC": [dt.date(2026, 10, 23)]}, client=FakeClient())
    assert problems == [] and len(rows) == 1
    assert dict(zip(run_daily.COLUMNS, rows[0]))["Source"] == "cme-web"


# ------------------------------------------------ bulletin outranks the web --

def test_bulletin_replaces_a_row_the_repair_pass_filled(history, monkeypatch):
    """
    If the repair path got there first because the bulletin was late, the
    bulletin must overwrite it when it arrives - not be silently discarded.
    """
    day = dt.date.today()
    stamp = day.strftime("%d/%m/%Y")
    web = ["CL", stamp, "1", "2", "3", "99.0", "0.5", "0.005", "0.004",
           "Bullish", "CL DEC26", "98.5", "99.9", "98.0", "cme-web"]
    history.write_text(",".join(run_daily.COLUMNS) + "\n" + ",".join(web) + "\n")

    monkeypatch.setattr(run_daily.cb, "extract", lambda *a, **k: [_row("CL", day)])
    monkeypatch.setattr(run_daily, "catch_up", lambda seen: [])
    monkeypatch.setattr(run_daily, "before_release", lambda now=None: False)
    monkeypatch.setattr(run_daily.sys, "argv", ["run_daily.py", "--pdf-dir", "."])
    assert run_daily.main() == 0

    rows = list(csv.reader(history.read_text().splitlines()))[1:]
    assert len(rows) == 1, "should have replaced, not appended"
    got = dict(zip(run_daily.COLUMNS, rows[0]))
    assert got["Source"] == "bulletin"
    assert got["Settlement Price"] == "4"        # from the bulletin row


def test_a_bulletin_row_is_never_downgraded(history, monkeypatch):
    """The reverse must not happen: the web must not overwrite the bulletin."""
    day = dt.date.today()
    stamp = day.strftime("%d/%m/%Y")
    good = ["CL", stamp, "1", "2", "3", "99.0", "0.5", "0.005", "0.004",
            "Bullish", "CL DEC26", "98.5", "99.9", "98.0", "bulletin"]
    history.write_text(",".join(run_daily.COLUMNS) + "\n" + ",".join(good) + "\n")
    _, seen = run_daily.read_history()
    # catch_up only ever considers keys absent from `seen`
    assert ("CL", stamp) in seen


def test_rerunning_after_an_upgrade_changes_nothing(history, monkeypatch):
    """Upgrade once, then stay put - no churn on later ticks."""
    day = dt.date.today()
    monkeypatch.setattr(run_daily.cb, "extract", lambda *a, **k: [_row("CL", day)])
    monkeypatch.setattr(run_daily, "catch_up", lambda seen: [])
    monkeypatch.setattr(run_daily, "before_release", lambda now=None: False)
    monkeypatch.setattr(run_daily.sys, "argv", ["run_daily.py", "--pdf-dir", "."])
    run_daily.main()
    first = history.read_text()
    run_daily.main()
    assert history.read_text() == first


# ------------------------------------------- the real client's own surface --

def test_cme_client_exposes_the_methods_fetch_missing_calls():
    """
    Every other web test injects a fake client, so a break in the real class
    went unnoticed until it ran on GitHub: a module-level function had been
    pasted inside the class body, ending it early and swallowing `volume`
    as a nested function. Assert the real surface.
    """
    for name in ("warm", "json", "settlements", "volume"):
        assert callable(getattr(cme_web.Cme, name, None)), f"Cme.{name} missing"
    assert callable(getattr(cme_web, "check_final", None)), \
        "check_final must be module level, not inside Cme"


def test_real_client_end_to_end_over_a_stubbed_socket(monkeypatch):
    """
    Drive the genuine Cme through warm -> json -> settlements/volume ->
    build_row, stubbing only the network. This is the path that actually
    runs on GitHub.
    """
    day = dt.date(2026, 10, 23)
    settle_payload = json.dumps({
        "reportType": "Final", "tradeDate": f"{day:%m/%d/%Y}",
        "settlements": [{"month": "DEC 26", "open": "4032.8", "high": "4081.0",
                         "low": "4025.5", "settle": "4074.6", "change": "+36.2"},
                        {"month": "Total"}]}).encode()
    volume_payload = json.dumps({
        "tradeDate": f"{day:%Y%m%d}",
        "totals": {"globex": "154,427", "atClose": "396,810", "change": "-4,115"},
        "monthData": [{"month": "DEC 2026", "atClose": "396,810"},
                      {"month": "Total", "atClose": "999,999"}]}).encode()

    def behaviour(url, hdrs):
        if "/CmeWS/mvc/Settlements/" in url:
            return _FakeResponse(settle_payload)
        if "/CmeWS/mvc/Volume/" in url:
            return _FakeResponse(volume_payload)
        return _FakeResponse(b"<html></html>")

    c, sent = _client(monkeypatch, behaviour)
    rows, problems, _ = cme_web.fetch_missing({"GC": [day]}, client=c)
    assert problems == [], problems
    assert len(rows) == 1
    got = dict(zip(run_daily.COLUMNS, rows[0]))
    assert got["Contract"] == "GC DEC26"          # 'Total' row ignored
    assert got["Session High"] == "4081"
    assert got["Source"] == "cme-web"
    # and it really did warm the page before asking for JSON
    assert sent[0][0].endswith(".settlements.html")


# -------------------------------------------------- partial rows are safe ---

def test_a_contract_that_did_not_trade_still_produces_a_row():
    """
    A contract printing '----' for open/high/low leaves the derived
    percentages with nothing to divide. Formatting None raised, which failed
    the whole run and lost the day's other five instruments too.
    """
    r = _row("GC", dt.date(2026, 11, 26))
    r.settlement_pct = r.delta_rth = None
    r.session_open = r.session_high = r.session_low = None
    cells = run_daily._cells(r)
    assert len(cells) == len(run_daily.COLUMNS)
    d = dict(zip(run_daily.COLUMNS, cells))
    assert d["Instrument"] == "GC" and d["Settlement Price"] == "4"
    for blank in ("Settlement % Chg", "Delta RTH", "Session Open",
                  "Session High", "Session Low"):
        assert d[blank] == "", blank
    assert d["Source"] == "bulletin"


def test_one_broken_instrument_does_not_lose_the_others(history, monkeypatch):
    """The surviving five instruments must still be written."""
    day = dt.date.today()
    good = _row("CL", day)
    bad = _row("GC", day)
    bad.settlement_pct = bad.delta_rth = bad.session_open = None
    monkeypatch.setattr(run_daily.cb, "extract", lambda *a, **k: [good, bad])
    monkeypatch.setattr(run_daily, "catch_up", lambda seen: [])
    monkeypatch.setattr(run_daily, "before_release", lambda now=None: False)
    monkeypatch.setattr(run_daily.sys, "argv", ["run_daily.py", "--pdf-dir", "."])
    assert run_daily.main() == 0
    rows = list(csv.reader(history.read_text().splitlines()))[1:]
    assert sorted(r[0] for r in rows) == ["CL", "GC"]


def test_every_column_is_filled_on_a_normal_day():
    """On an ordinary trading day no cell should be blank."""
    r = _row("CL", dt.date(2026, 10, 29))
    cells = run_daily._cells(r)
    blanks = [c for c, v in zip(run_daily.COLUMNS, cells) if v == ""]
    assert blanks == [], f"unexpectedly blank: {blanks}"
