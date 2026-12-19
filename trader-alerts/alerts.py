#!/usr/bin/env python3
"""Price alerts and market clocks for trader-alerts. Standard library only.

    python3 alerts.py clock                          # is the NYSE open? next open / close
    python3 alerts.py clock --market NSE              # same, for India's National Stock Exchange
    python3 alerts.py clock --market XETRA             # same, for Germany's Xetra / Frankfurt
    python3 alerts.py quote AAPL KO --write          # quotes -> trader/prices.json
    python3 alerts.py quote RELIANCE.NS SAP.DE --write  # Indian (.NS/.BO) and German (.DE) tickers
    python3 alerts.py quote --holdings --write       # every ticker in your portfolio and targets
    python3 alerts.py add --symbol AAPL --above 350  # rules live in trader/alerts.json
    python3 alerts.py add --symbol BAC --stop 50
    python3 alerts.py add --symbol KO --pct 3
    python3 alerts.py add --opening-bell
    python3 alerts.py add --opening-bell --market NSE --id nse-bell
    python3 alerts.py check                          # rings what hit, once; exit 1 if nothing rang
    python3 alerts.py list
    python3 alerts.py reset aapl-above-350

Rule types:
  above         the price is at or above "price" (a target)
  below / stop  the price is at or below "price" (a stop or a dip to buy)
  pct_move      the price moved "pct" percent or more from the previous close
                (or from "ref" if you give one); "direction": "up" or "down"
  opening_bell  the market opened today (rings once per trading day); defaults
                to NYSE, or pass "market": "NSE" / "XETRA" on the rule

An above / below alert rings ONCE and then stays quiet until you reset it,
unless the rule has "rearm": true (it re-arms when the price crosses back).
A pct_move alert rings at most once per day.

Markets known to the clock: NYSE (United States), NSE (India's National Stock
Exchange, Mumbai) and XETRA (Germany's Xetra / Frankfurt Stock Exchange).
above/below/stop/pct_move rules work for any ticker your quote source carries,
US or not; only the clock and the opening_bell rule type need a --market.

Quotes (free, delayed, for alerts only, never for placing orders):
  yahoo   https://query1.finance.yahoo.com/v8/finance/chart/AAPL (unofficial
          JSON, one request per ticker; the default). Indian tickers use the
          Yahoo suffix .NS (NSE) or .BO (BSE), e.g. RELIANCE.NS, TCS.BO.
          German tickers use .DE (Xetra), e.g. SAP.DE, SIE.DE.
  stooq   https://stooq.com/q/l/?s=aapl.us&f=sd2t2ohlcv&h&e=csv (Stooq's free
          CSV; it answered 404 on 2026-10-13, kept for when it is back).
          Stooq also carries .DE tickers the same way (e.g. sap.de); it has
          no confirmed coverage of Indian exchanges, so use --source yahoo
          (the default) for .NS / .BO tickers.
  --offline DIR reads DIR/<source>-<TICKER>.json|csv instead of the network.

NYSE calendar: the 2026 and 2027 holidays and 1:00 p.m. early closes as
published at https://www.nyse.com/markets/hours-calendars (read 2026-10-13).
NSE calendar: the 2026 trading holidays (equity/F&O segment) as published in
NSE circular NSE/FAOP/71777 (read 2025-12-12); 2027 is not published yet.
XETRA calendar: the 2026 non-trading days and the Dec 30 early close as
published in Deutsche Börse's 2026 Handelskalender (read 2026-12-19).
Outside the years each market covers, the clock says the holiday list is
unknown.
"""

import argparse
import csv
import datetime
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; trader-skill-pro/1.1; +https://github.com/A-jha383/trader-skill-pro)"
PAUSE = 0.5  # seconds between requests: be polite to free endpoints

NYSE_HOLIDAYS = {
    "2026-01-01": "New Year's Day",
    "2026-01-19": "Martin Luther King, Jr. Day",
    "2026-02-16": "Washington's Birthday",
    "2026-04-03": "Good Friday",
    "2026-05-25": "Memorial Day",
    "2026-06-19": "Juneteenth National Independence Day",
    "2026-07-03": "Independence Day (observed)",
    "2026-09-07": "Labor Day",
    "2026-11-26": "Thanksgiving Day",
    "2026-12-25": "Christmas Day",
    "2027-01-01": "New Year's Day",
    "2027-01-18": "Martin Luther King, Jr. Day",
    "2027-02-15": "Washington's Birthday",
    "2027-03-26": "Good Friday",
    "2027-05-31": "Memorial Day",
    "2027-06-18": "Juneteenth National Independence Day (observed)",
    "2027-07-05": "Independence Day (observed)",
    "2027-09-06": "Labor Day",
    "2027-11-25": "Thanksgiving Day",
    "2027-12-24": "Christmas Day (observed)",
}
NYSE_EARLY_CLOSE = {  # 1:00 p.m. ET
    "2026-11-27": "day after Thanksgiving",
    "2026-12-24": "Christmas Eve",
    "2027-11-26": "day after Thanksgiving",
}
CALENDAR_YEARS = (2026, 2027)
OPEN = datetime.time(9, 30)
CLOSE = datetime.time(16, 0)
EARLY = datetime.time(13, 0)

# NSE (India) trading holidays for 2026, from circular NSE/FAOP/71777
# (National Stock Exchange of India, dated 2025-12-12, read 2026-12-19).
# Weekend holidays the circular also lists (e.g. Mahashivratri, a Sunday) are
# left out here, same as NYSE_HOLIDAYS only lists weekday closures.
NSE_HOLIDAYS = {
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
}
NSE_CALENDAR_YEARS = (2026,)
NSE_OPEN = datetime.time(9, 15)
NSE_CLOSE = datetime.time(15, 30)
# Not modelled as trading days (hours are special-cased by NSE and announced
# separately each year): 2026-02-01, a Sunday Union Budget live session, and
# 2026-11-08, a Sunday Diwali Laxmi Pujan Muhurat trading session.

# Xetra / Frankfurt Stock Exchange (FWB) non-trading days for 2026, from
# Deutsche Börse's 2026 Handelskalender (cashmarket.deutsche-boerse.com, read
# 2026-12-19). Dec 24 and Dec 31 are settlement days with no trading.
XETRA_HOLIDAYS = {
    "2026-01-01": "New Year's Day",
    "2026-04-03": "Good Friday",
    "2026-04-06": "Easter Monday",
    "2026-05-01": "Labour Day",
    "2026-12-24": "Christmas Eve (settlement day, no trading)",
    "2026-12-25": "Christmas Day",
    "2026-12-31": "New Year's Eve (settlement day, no trading)",
}
XETRA_EARLY_CLOSE = {  # 2:00 p.m. CET, the year's last trading session
    "2026-12-30": "last trading session of the year",
}
XETRA_CALENDAR_YEARS = (2026,)
XETRA_OPEN = datetime.time(9, 0)
XETRA_CLOSE = datetime.time(17, 30)
XETRA_EARLY = datetime.time(14, 0)

# One entry per market the clock knows. "offset" takes a naive UTC datetime
# and returns its timedelta offset from UTC (DST-aware for NYSE and XETRA,
# fixed for NSE, which has none).
MARKETS = {
    "NYSE": {
        "label": "NYSE", "city": "New York", "currency": "USD", "source": "nyse.com",
        "open": OPEN, "close": CLOSE, "early_close": NYSE_EARLY_CLOSE, "early_close_time": EARLY,
        "holidays": NYSE_HOLIDAYS, "calendar_years": CALENDAR_YEARS,
        "offset": lambda utc: datetime.timedelta(hours=eastern_offset(utc)),
        "utc_candidates": (datetime.timedelta(hours=-4), datetime.timedelta(hours=-5)),
    },
    "NSE": {
        "label": "NSE", "city": "Mumbai", "currency": "INR", "source": "nseindia.com",
        "open": NSE_OPEN, "close": NSE_CLOSE, "early_close": {}, "early_close_time": None,
        "holidays": NSE_HOLIDAYS, "calendar_years": NSE_CALENDAR_YEARS,
        "offset": lambda utc: datetime.timedelta(hours=5, minutes=30),
        "utc_candidates": (datetime.timedelta(hours=5, minutes=30),),
    },
    "XETRA": {
        "label": "XETRA", "city": "Frankfurt", "currency": "EUR", "source": "xetra.com",
        "open": XETRA_OPEN, "close": XETRA_CLOSE, "early_close": XETRA_EARLY_CLOSE,
        "early_close_time": XETRA_EARLY, "holidays": XETRA_HOLIDAYS, "calendar_years": XETRA_CALENDAR_YEARS,
        "offset": lambda utc: _cet_offset(utc),
        "utc_candidates": (datetime.timedelta(hours=2), datetime.timedelta(hours=1)),
    },
}


class AlertError(Exception):
    pass


# ---------------------------------------------------------------- time

def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def _last_sunday(year, month):
    nxt = datetime.date(year + 1, 1, 1) if month == 12 else datetime.date(year, month + 1, 1)
    d = nxt - datetime.timedelta(days=1)
    return d - datetime.timedelta(days=(d.weekday() - 6) % 7)


def eastern_offset(utc):
    """Hours from UTC for New York: -4 in daylight time, -5 otherwise.
    DST runs from 2:00 a.m. on the second Sunday of March to 2:00 a.m. on the
    first Sunday of November (US rule since 2007)."""
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))   # 2:00 EST
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))    # 2:00 EDT
    naive = utc.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def _cet_offset(utc):
    """CEST (+2) or CET (+1) for Frankfurt. EU DST: 1:00 a.m. UTC on the last
    Sunday of March to 1:00 a.m. UTC on the last Sunday of October."""
    y = utc.year
    start = datetime.datetime.combine(_last_sunday(y, 3), datetime.time(1, 0))
    end = datetime.datetime.combine(_last_sunday(y, 10), datetime.time(1, 0))
    naive = utc.replace(tzinfo=None)
    return datetime.timedelta(hours=2) if start <= naive < end else datetime.timedelta(hours=1)


def to_local(utc, market="NYSE"):
    return utc.replace(tzinfo=None) + MARKETS[market]["offset"](utc)


def local_to_utc(local, market="NYSE"):
    m = MARKETS[market]
    for off in m["utc_candidates"]:
        utc = local - off
        if m["offset"](utc) == off:
            return utc
    return local - m["utc_candidates"][0]


def to_eastern(utc):
    return to_local(utc, "NYSE")


def eastern_to_utc(local):
    return local_to_utc(local, "NYSE")


def parse_now(text, market="NYSE"):
    """ISO time -> naive UTC. A time without an offset is taken as the market's local time."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise AlertError("--now wants an ISO time like 2026-10-13T09:31 (local) or ...Z (UTC)")
    if dt.tzinfo is None:
        return local_to_utc(dt, market)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def trading_day(d, market="NYSE"):
    """(is_trading_day, reason). Weekends and the market's holiday list."""
    if d.weekday() >= 5:
        return False, "weekend"
    m = MARKETS[market]
    name = m["holidays"].get(d.isoformat())
    if name:
        return False, "%s holiday: %s" % (m["label"], name)
    return True, ""


def session(d, market="NYSE"):
    """(open_time, close_time) in the market's local time, or None if closed all day."""
    ok, _ = trading_day(d, market)
    if not ok:
        return None
    m = MARKETS[market]
    close = m["early_close_time"] if d.isoformat() in m["early_close"] else m["close"]
    return m["open"], close


def market_status(now_utc, market="NYSE"):
    m = MARKETS[market]
    local = to_local(now_utc, market)
    d = local.date()
    ok, reason = trading_day(d, market)
    st = {"market": market, "now_local": local.strftime("%Y-%m-%d %H:%M"), "date": d.isoformat(),
          "weekday": local.strftime("%A"), "calendar_known": d.year in m["calendar_years"],
          "open": False, "reason": reason, "early_close": m["early_close"].get(d.isoformat())}
    s = session(d, market)
    if s:
        o, c = s
        st["opens"], st["closes"] = o.strftime("%H:%M"), c.strftime("%H:%M")
        if o <= local.time() < c:
            st["open"] = True
            st["reason"] = "regular session"
        elif local.time() < o:
            st["reason"] = "before the open"
        else:
            st["reason"] = "after the close"
    # next open
    nd = d if (s and local.time() < s[0]) else d + datetime.timedelta(days=1)
    for _ in range(15):
        s2 = session(nd, market)
        if s2:
            st["next_open"] = "%s %s" % (nd.isoformat(), s2[0].strftime("%H:%M"))
            break
        nd += datetime.timedelta(days=1)
    return st


# ---------------------------------------------------------------- quotes

# Yahoo/Stooq exchange suffixes for non-US tickers: the dot before these is a
# market, not a share class (unlike "BRK.B", where Yahoo wants "BRK-B").
FOREIGN_SUFFIXES = {"NS": "NSE (India)", "BO": "BSE (India)", "DE": "Xetra / Frankfurt (Germany)"}


def _suffix(sym):
    """("SYM", "NS") for a recognised foreign suffix, else (sym, None)."""
    if "." in sym:
        base, suf = sym.rsplit(".", 1)
        if suf.upper() in FOREIGN_SUFFIXES:
            return base, suf.upper()
    return sym, None


def stooq_url(sym):
    base, suf = _suffix(sym.upper())
    if suf:
        return "https://stooq.com/q/l/?s=%s.%s&f=sd2t2ohlcv&h&e=csv" % (base.lower(), suf.lower())
    return "https://stooq.com/q/l/?s=%s.us&f=sd2t2ohlcv&h&e=csv" % sym.lower().replace(".", "-")


def yahoo_url(sym):
    base, suf = _suffix(sym.upper())
    full = "%s.%s" % (base, suf) if suf else sym.upper().replace(".", "-")
    return "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=1d" % full


def parse_stooq(text, sym):
    """Symbol,Date,Time,Open,High,Low,Close,Volume -> quote. N/D means no data."""
    rows = list(csv.DictReader(io.StringIO(text.strip())))
    if not rows:
        raise AlertError("Stooq returned no rows for %s" % sym)
    r = {k.strip().lower(): (v or "").strip() for k, v in rows[0].items() if k}
    close = r.get("close", "")
    if not close or close.upper() == "N/D":
        raise AlertError("Stooq has no data for %s (check the ticker)" % sym)

    def f(k):
        v = r.get(k, "")
        try:
            return float(v)
        except ValueError:
            return None
    return {"symbol": sym.upper(), "price": float(close), "open": f("open"), "high": f("high"),
            "low": f("low"), "prev_close": None, "time": ("%s %s" % (r.get("date", ""), r.get("time", ""))).strip(),
            "source": "stooq"}


def parse_yahoo(text, sym):
    try:
        data = json.loads(text)
        res = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise AlertError("Yahoo returned something unexpected for %s" % sym)
    if not res:
        err = (data.get("chart") or {}).get("error") or {}
        raise AlertError("Yahoo has no data for %s: %s" % (sym, err.get("description", "unknown ticker")))
    m = res[0].get("meta", {})
    price = m.get("regularMarketPrice")
    if price is None:
        raise AlertError("Yahoo has no price for %s" % sym)
    t = m.get("regularMarketTime")
    when = (datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if t else "")
    q = (res[0].get("indicators", {}).get("quote") or [{}])[0]
    opens = [x for x in (q.get("open") or []) if x is not None]
    return {"symbol": sym.upper(), "price": float(price), "open": opens[-1] if opens else None,
            "high": m.get("regularMarketDayHigh"), "low": m.get("regularMarketDayLow"),
            "prev_close": m.get("previousClose") or m.get("chartPreviousClose"), "time": when,
            "currency": m.get("currency"), "source": "yahoo"}


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise AlertError("%s answered HTTP %d" % (url.split("?")[0], e.code))
    except urllib.error.URLError as e:
        raise AlertError("could not reach %s: %s" % (url.split("/")[2], e.reason))


def get_quotes(symbols, source="yahoo", offline=None, pause=PAUSE):
    """{SYM: quote} and [errors]. One request per ticker, with a pause between."""
    quotes, errors = {}, []
    for i, sym in enumerate(symbols):
        sym = sym.upper()
        try:
            if offline:
                ext = "csv" if source == "stooq" else "json"
                path = os.path.join(offline, "%s-%s.%s" % (source, sym, ext))
                if not os.path.exists(path):
                    raise AlertError("no offline quote file %s" % path)
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            else:
                if i and pause:
                    time.sleep(pause)
                text = fetch(stooq_url(sym) if source == "stooq" else yahoo_url(sym))
            quotes[sym] = parse_stooq(text, sym) if source == "stooq" else parse_yahoo(text, sym)
        except AlertError as e:
            errors.append(str(e))
    return quotes, errors


def write_prices(path, quotes, now_utc, source):
    old = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        except (ValueError, OSError):
            old = {}
    prices = dict(old.get("prices", {}))
    detail = dict(old.get("detail", {}))
    for s, q in quotes.items():
        prices[s] = q["price"]
        detail[s] = {"prev_close": q.get("prev_close"), "time": q.get("time"), "source": q.get("source"),
                     "currency": q.get("currency")}
    doc = {"as_of": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": source,
           "note": "Delayed quotes for alerts and sizing checks. Your broker's price is the one that fills.",
           "prices": prices, "detail": detail}
    _write(path, doc)
    return doc


def _write(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def _read(path, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise AlertError("%s is not valid JSON: %s" % (path, e))


# ---------------------------------------------------------------- rules

PRICE_TYPES = {"above", "below", "stop", "target", "pct_move", "opening_bell"}


def validate(rule):
    t = rule.get("type")
    if t not in PRICE_TYPES:
        raise AlertError("rule %s: unknown type %r" % (rule.get("id"), t))
    if t != "opening_bell" and not rule.get("symbol"):
        raise AlertError("rule %s needs a symbol" % rule.get("id"))
    if t in ("above", "below", "stop", "target") and not isinstance(rule.get("price"), (int, float)):
        raise AlertError("rule %s needs a numeric price" % rule.get("id"))
    if t == "pct_move" and not isinstance(rule.get("pct"), (int, float)):
        raise AlertError("rule %s needs a numeric pct" % rule.get("id"))
    if rule.get("market") and rule["market"] not in MARKETS:
        raise AlertError("rule %s: unknown market %r (know %s)" % (
            rule.get("id"), rule["market"], ", ".join(sorted(MARKETS))))


def evaluate(rules, quotes, status, state, now_utc):
    """Pure function. Returns (rings, new_state). Each ring: {id, symbol, message}."""
    state = json.loads(json.dumps(state or {}))
    rung = state.setdefault("rung", {})
    today = status["date"]
    rings = []
    for r in rules:
        validate(r)
        rid = r.get("id") or "%s-%s" % (r.get("symbol", "market"), r["type"])
        typ = {"stop": "below", "target": "above"}.get(r["type"], r["type"])
        if typ == "opening_bell":
            mkt = r.get("market", "NYSE")
            st = status if mkt == status.get("market") else market_status(now_utc, mkt)
            if st["open"] and rung.get(rid, "")[:10] != st["date"]:
                m = MARKETS[mkt]
                early = ""
                if st.get("early_close"):
                    early = ", early close today at %s %s (%s)" % (
                        m["early_close_time"].strftime("%H:%M"), m["city"], st["early_close"])
                rings.append({"id": rid, "symbol": "", "message": "Opening bell: the %s is open (%s %s)%s."
                              % (m["label"], st["now_local"], m["city"], early)})
                rung[rid] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            continue
        sym = r["symbol"].upper()
        q = quotes.get(sym)
        if not q:
            continue
        p = q["price"]
        if typ in ("above", "below"):
            hit = p >= r["price"] if typ == "above" else p <= r["price"]
            if hit and rid not in rung:
                word = "at or above" if typ == "above" else "at or below"
                label = {"stop": "stop", "target": "target"}.get(r["type"], typ)
                rings.append({"id": rid, "symbol": sym, "message": "%s %s $%.2f is %s your %s $%s%s."
                              % (sym, "is" if status["open"] else "last", p, word, label, _n(r["price"]),
                                 (" (" + r["note"] + ")") if r.get("note") else "")})
                rung[rid] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            elif not hit and rid in rung and r.get("rearm"):
                del rung[rid]
        elif typ == "pct_move":
            ref = r.get("ref") or q.get("prev_close") or q.get("open")
            if not ref:
                continue
            move = 100.0 * (p / float(ref) - 1)
            want = r.get("direction")
            hit = abs(move) >= r["pct"] and (not want or (want == "up") == (move > 0))
            if hit and rung.get(rid, "")[:10] != today:
                rings.append({"id": rid, "symbol": sym, "message": "%s moved %+.2f%% to $%.2f (from $%.2f)."
                              % (sym, move, p, float(ref))})
                rung[rid] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    state["last_check"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return rings, state


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


# ---------------------------------------------------------------- commands

def holdings(a):
    syms = []
    pf = _read(a.portfolio, {})
    for p in pf.get("positions", []):
        syms.append(str(p.get("ticker") or p.get("symbol") or "").upper())
    tg = _read(a.targets, {})
    for w in tg.get("weights", []) if isinstance(tg, dict) else []:
        syms.append(str(w.get("ticker") or w.get("symbol") or "").upper())
    return [s for s in syms if s]


def _dedupe(items):
    out = []
    for s in items:
        if s and s not in out:
            out.append(s)
    return out


def _sign(currency):
    return {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥"}.get(currency, "$")


def cmd_clock(a):
    market = a.market
    m = MARKETS[market]
    st = market_status(parse_now(a.now, market), market)
    if a.json:
        print(json.dumps(st, indent=2))
    else:
        print("%s %s (%s): %s %s, %s." % (m["city"], st["now_local"], st["weekday"], m["label"],
                                          "OPEN" if st["open"] else "closed", st["reason"]))
        if st.get("opens"):
            print("Today's session: %s to %s%s." % (st["opens"], st["closes"],
                                                    (" (early close: %s)" % st["early_close"]) if st.get("early_close") else ""))
        if not st["open"] and st.get("next_open"):
            print("Next open: %s %s." % (st["next_open"], m["city"]))
        if not st["calendar_known"]:
            print("Holiday list covers %s only: check %s for this date." % (
                " and ".join(map(str, m["calendar_years"])), m["source"]))
    return 0 if st["open"] else 1


def cmd_quote(a):
    syms = _dedupe([s.upper() for s in a.symbols] + (holdings(a) if a.holdings else []))
    if not syms:
        raise AlertError("which tickers? alerts.py quote AAPL KO, or --holdings")
    now = parse_now(a.now, a.market)
    quotes, errors = get_quotes(syms, a.source, a.offline)
    if a.write and quotes:
        write_prices(a.write, quotes, now, a.source)
    if a.json:
        print(json.dumps({"quotes": quotes, "errors": errors}, indent=2))
    else:
        for s in syms:
            q = quotes.get(s)
            if q:
                sign = _sign(q.get("currency"))
                chg = ""
                if q.get("prev_close"):
                    chg = " (%+.2f%% vs prev close %s%.2f)" % (100.0 * (q["price"] / q["prev_close"] - 1), sign, q["prev_close"])
                print("%-6s %s%.2f%s  %s  [%s]" % (s, sign, q["price"], chg, q.get("time", ""), q["source"]))
        for e in errors:
            print("error: " + e)
        if a.write and quotes:
            print("Wrote %d price(s) to %s." % (len(quotes), a.write))
        print("Quotes are delayed and for alerts only. Your broker's price is the one that fills.")
    return 0 if quotes else 1


def cmd_check(a):
    doc = _read(a.rules, None)
    if not doc or not doc.get("rules"):
        raise AlertError("no rules in %s: add one with alerts.py add --symbol AAPL --above 350" % a.rules)
    rules = doc["rules"]
    now = parse_now(a.now, a.market)
    status = market_status(now, a.market)
    syms = _dedupe([str(r.get("symbol", "")).upper() for r in rules if r.get("type") != "opening_bell"])
    quotes, errors = (get_quotes(syms, a.source, a.offline) if syms else ({}, []))
    state = _read(a.state, {})
    rings, state = evaluate(rules, quotes, status, state, now)
    if not a.no_write:
        _write(a.state, state)
        if quotes:
            write_prices(a.prices_out, quotes, now, a.source)
    if a.json:
        print(json.dumps({"market": status, "rings": rings, "errors": errors,
                          "quotes": {s: q["price"] for s, q in quotes.items()}}, indent=2))
    else:
        m = MARKETS[a.market]
        print("%s %s (%s %s, %s)." % (m["label"], "OPEN" if status["open"] else "closed", status["now_local"],
                                      m["city"], status["reason"]))
        for r in rings:
            print("ALERT " + r["message"])
        if not rings:
            print("Nothing hit. %d rule(s) watched." % len(rules))
        for e in errors:
            print("error: " + e)
        if rings:
            print("An alert is information, not an order. To act on one, size it (trader-budget or "
                  "trader-rebalance), check it (trader-risk) and say yes to it (trader-broker).")
    return 0 if rings else 1


def cmd_add(a):
    doc = _read(a.rules, {"rules": []})
    doc.setdefault("rules", [])
    if a.opening_bell:
        rule = {"id": a.id or "opening-bell", "type": "opening_bell"}
        if a.market and a.market != "NYSE":
            rule["market"] = a.market
    else:
        if not a.symbol:
            raise AlertError("--symbol is required (or --opening-bell)")
        sym = a.symbol.upper()
        if a.above is not None:
            rule = {"type": "above", "price": a.above}
        elif a.below is not None:
            rule = {"type": "below", "price": a.below}
        elif a.stop is not None:
            rule = {"type": "stop", "price": a.stop}
        elif a.pct is not None:
            rule = {"type": "pct_move", "pct": a.pct}
            if a.direction:
                rule["direction"] = a.direction
        else:
            raise AlertError("give one of --above, --below, --stop or --pct")
        val = rule.get("price", rule.get("pct"))
        rule = dict({"id": a.id or ("%s-%s-%s" % (sym.lower(), rule["type"], _n(val)))}, symbol=sym, **rule)
        if a.rearm:
            rule["rearm"] = True
        if a.note:
            rule["note"] = a.note
    validate(rule)
    if any(r.get("id") == rule["id"] for r in doc["rules"]):
        raise AlertError("a rule with id %s already exists" % rule["id"])
    doc["rules"].append(rule)
    _write(a.rules, doc)
    print("Added %s: %s" % (rule["id"], json.dumps(rule)))
    return 0


def cmd_list(a):
    doc = _read(a.rules, {"rules": []})
    state = _read(a.state, {})
    if not doc.get("rules"):
        print("No rules yet.")
        return 1
    for r in doc["rules"]:
        rid = r.get("id")
        rung = state.get("rung", {}).get(rid)
        print("%-24s %s%s" % (rid, json.dumps({k: v for k, v in r.items() if k != "id"}),
                              ("  (rang %s)" % rung) if rung else ""))
    return 0


def cmd_reset(a):
    state = _read(a.state, {})
    if a.id not in state.get("rung", {}):
        print("%s has not rung (nothing to reset)." % a.id)
        return 1
    del state["rung"][a.id]
    _write(a.state, state)
    print("Re-armed %s." % a.id)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Price alerts and market clocks (trader-alerts): "
                                               "NYSE, NSE (India) and XETRA (Germany).")
    sub = ap.add_subparsers(dest="cmd")
    markets = sorted(MARKETS)

    def net(p):
        p.add_argument("--source", default="yahoo", choices=["yahoo", "stooq"])
        p.add_argument("--offline", metavar="DIR", help="read <source>-<TICKER>.json|csv files, no network")
        p.add_argument("--now", help="pretend it is this time (ISO; no offset = the market's local time)")
        p.add_argument("--market", default="NYSE", choices=markets,
                       help="which market's calendar/timezone --now and the header use (default NYSE)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("clock", help="is the market open? (NYSE, NSE or XETRA)")
    p.add_argument("--now")
    p.add_argument("--market", default="NYSE", choices=markets, help="NYSE (default), NSE (India) or XETRA (Germany)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("quote", help="latest delayed quotes")
    net(p)
    p.add_argument("symbols", nargs="*")
    p.add_argument("--holdings", action="store_true", help="add tickers from your portfolio and targets")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--targets", default="trader/targets.json")
    p.add_argument("--write", nargs="?", const="trader/prices.json", metavar="PATH",
                   help="save to prices.json (default trader/prices.json)")
    p = sub.add_parser("check", help="check every rule, ring what hit")
    net(p)
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p.add_argument("--prices-out", default="trader/prices.json")
    p.add_argument("--no-write", action="store_true")
    p = sub.add_parser("add", help="add a rule")
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--symbol")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--above", type=float)
    g.add_argument("--below", type=float)
    g.add_argument("--stop", type=float)
    g.add_argument("--pct", type=float)
    g.add_argument("--opening-bell", action="store_true")
    p.add_argument("--direction", choices=["up", "down"])
    p.add_argument("--rearm", action="store_true")
    p.add_argument("--note")
    p.add_argument("--id")
    p.add_argument("--market", choices=markets, help="for --opening-bell: which market's bell (default NYSE)")
    p = sub.add_parser("list", help="list the rules")
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p = sub.add_parser("reset", help="re-arm a rule that rang")
    p.add_argument("id")
    p.add_argument("--state", default="trader/state/alerts.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"clock": cmd_clock, "quote": cmd_quote, "check": cmd_check, "add": cmd_add,
                "list": cmd_list, "reset": cmd_reset}[a.cmd](a)
    except AlertError as e:
        print("alerts.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
