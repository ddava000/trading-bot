"""
Weekly performance review for the Alpaca bot.
Pulls account performance from Alpaca, scores it against SPY (the honest
benchmark), summarizes the week's trades + their entry context, and emails it.

Reuses config/helpers from alpaca_bot.py. Run weekly via alpaca-review.yml.
"""

import os, json
from datetime import datetime, timedelta, timezone
import alpaca_bot as bot   # config, send_email, alpaca_get, yf_ohlcv, MODE


def _f(x, d=0.0):
    try: return float(x)
    except Exception: return d


# Margin (percentage points) below which the bot-vs-SPY gap is treated as a tie rather than a
# decisive BEAT/TRAILED. LAPTOP BOT (2026-11-09) measured a 0.43-point spread between two
# defensible readings of the SAME week's Arm A return, back when the two legs were not anchored to
# the same dates. Both legs now run between the same two dates (week_legs), which removes most of
# that spread; the band is kept as it was, because narrowing it is a separate decision.
PERF_TIE_BAND_PTS = 0.50


def _day(ts):
    """Epoch seconds -> the ET calendar date. Alpaca stamps each daily point at 20:00 ET of its session
    (17:00 ET on a half day), which is 01:00 UTC the NEXT day: read as a UTC date it lands a day late."""
    return datetime.fromtimestamp(int(ts), timezone.utc).astimezone(bot.ET_TZ).strftime("%Y-%m-%d")


def _show(d):
    return datetime.strptime(d, "%Y-%m-%d").strftime("%a %m-%d")


def history_points(hist):
    """[(ET date, equity, profit_loss)] from Alpaca portfolio history, in order, with the DATES KEPT. The old reader kept equities
    only, so nothing downstream could say which sessions it was looking at. Points with no positive equity are dropped."""
    if not isinstance(hist, dict):
        return []
    eq, pl = hist.get("equity") or [], hist.get("profit_loss") or []
    out = []
    for i, ts in enumerate(hist.get("timestamp") or []):
        v = _f(eq[i] if i < len(eq) else None, None)
        if v is None or v <= 0:
            continue
        try:
            d = _day(ts)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        out.append((d, v, _f(pl[i] if i < len(pl) else None, None)))
    return out


def spy_closes_by_date():
    """{ET date: SPY close} from Yahoo's chart endpoint (the same source and headers as bot.yf_ohlcv), or {} if it cannot be read.
    Yahoo stamps daily bars at 09:30 ET of the session, so the ET date is the session date."""
    try:
        r = bot.requests.get("https://query2.finance.yahoo.com/v8/finance/chart/SPY?interval=1d&range=1mo",
                             headers=bot.YF_HEADERS, timeout=10).json()["chart"]["result"][0]
        closes = r["indicators"]["quote"][0]["close"]
        return {_day(t): float(c) for t, c in zip(r.get("timestamp") or [], closes) if c is not None}
    except Exception:
        return {}


def _week_window(days, now_et):
    """(the last session before this week's Monday, the last COMPLETED session) among SPY's session dates `days`. Yahoo carries
    today's bar while the market is open, so today counts only from 16:00 ET."""
    today = now_et.strftime("%Y-%m-%d")
    monday = (now_et - timedelta(days=now_et.weekday())).strftime("%Y-%m-%d")
    done = [d for d in days if d < today or (d == today and now_et.hour >= 16)]
    before = [d for d in days if d < monday]
    return (before[-1] if before else None), (done[-1] if done else None)


def week_legs(hist, spy, now_et):
    """Arm A's week and SPY's week between the SAME two dates, or None when there is no Arm A history.

    START is the broker's base_value: the close of the session before the first daily point (proven on live data 2026-12-04:
    base_value of the week ending 11-27, 198.65, is the 11-20 point of the week before). It is used only when the first point's
    profit_loss bridges it to the first equity; otherwise the leg starts at the first point and the week is reported as short.
    END is the last published daily point. Alpaca publishes Friday's point hours after the close (still absent at 21:53 ET on
    11-27), so an evening run usually ends on Thursday. The SPY leg is computed from SPY's closes on exactly those two dates.

    A verdict is allowed only for the FULL week: start = the last session before this week's Monday, end = the last completed
    session. Anything else is shown with its dates and `why` says why there is no verdict. This is what went wrong before: on
    11-27 the Arm A leg was the Mon-to-Wed closes against five SPY sessions, and a decisive TRAILED was printed anyway; the session-count
    fix since (32b76786) would still have set it against SPY's Tue-to-Fri closes."""
    pts = history_points(hist)
    if not pts:
        return None
    days = sorted(spy or {})
    first_d, first_v, first_pl = pts[0]
    start_d, start_v = first_d, first_v
    base = _f((hist or {}).get("base_value"), None)
    prior = [d for d in days if d < first_d]
    if base and base > 0 and prior and first_pl is not None and abs(base + first_pl - first_v) <= 0.015:
        start_d, start_v = prior[-1], base
    end_d, end_v = pts[-1][0], pts[-1][1]

    legs = {"start": start_d, "end": end_d, "a_start": start_v, "a_end": end_v, "a_chg": end_v - start_v,
            "a_pct": None, "spy_pct": None, "sessions": sum(1 for d in days if start_d < d <= end_d), "why": []}
    if start_d >= end_d:
        legs["why"].append("Arm A's history covers no complete session yet")
        return legs
    legs["a_pct"] = (end_v - start_v) / start_v * 100
    if start_d in spy and end_d in spy:
        legs["spy_pct"] = (spy[end_d] - spy[start_d]) / spy[start_d] * 100

    want_start, want_end = _week_window(days, now_et)
    if not days:
        legs["why"].append("SPY closes could not be read")
    elif legs["spy_pct"] is None:
        missing = [d for d in (start_d, end_d) if d not in spy]
        legs["why"].append("Yahoo has no SPY close for " + " or ".join(_show(d) for d in missing))
    if want_end and end_d < want_end:
        legs["why"].append(f"the broker had not yet published Arm A's {_show(want_end)} close when this ran")
    if want_start and start_d > want_start:
        legs["why"].append(f"Arm A's history starts at the {_show(start_d)} close, after the week's opening close ({_show(want_start)})")
    return legs


def _perf_lines(legs, spy_week_pct=None):
    """The weekly equity-vs-SPY block. Returns (lines, Arm A week % or None).

    FAILS CLOSED. No usable history means no Arm A number and no verdict (LAPTOP BOT 2026-11-09: a failed fetch once printed a
    fabricated 0.00% week and a flattering BEAT). Every number carries its dates, and BEAT/TRAILED prints only when both legs
    cover the same FULL week (see week_legs). `spy_week_pct` is SPY over the expected week, shown when Arm A has no history."""
    lines = []
    if not legs or legs.get("a_pct") is None:
        lines.append("This week: equity history unavailable "
                     "(Alpaca portfolio-history returned no usable points); "
                     "week-vs-SPY comparison suppressed.")
        if spy_week_pct is not None:
            lines.append(f"SPY this week: {spy_week_pct:+.2f}%")
        lines.append("-> No bot-vs-SPY result: equity history was unavailable this run.")
        return lines, None

    span = f"{_show(legs['start'])} close to {_show(legs['end'])} close, {legs['sessions']} sessions"
    lines.append(f"This week: {legs['a_chg']:+,.2f}  ({legs['a_pct']:+.2f}%)   [Arm A: {span}]")
    if legs["spy_pct"] is not None:
        lines.append(f"SPY this week: {legs['spy_pct']:+.2f}%   [same dates]")
    if legs["why"]:
        lines.append("-> No verdict: " + "; ".join(legs["why"]) + ".")
    else:
        diff = legs["a_pct"] - legs["spy_pct"]
        if abs(diff) < PERF_TIE_BAND_PTS:
            lines.append(f"-> Bot roughly matched SPY (gap {diff:+.2f} pts, within the "
                         f"{PERF_TIE_BAND_PTS:.2f}-pt band; not a decisive result).")
        else:
            lines.append(f"-> Bot {'BEAT' if diff >= 0 else 'TRAILED'} SPY by {abs(diff):.2f} points.")
    return lines, legs["a_pct"]


def _spy_week_pct(spy, now_et):
    """SPY over the expected week alone (last close before Monday to the last completed session), for when Arm A has no history."""
    want_start, want_end = _week_window(sorted(spy or {}), now_et)
    if not want_start or not want_end or want_end <= want_start:
        return None
    return (spy[want_end] - spy[want_start]) / spy[want_start] * 100


def main(now_et=None):
    et = now_et or datetime.now(bot.ET_TZ)   # DST-correct ET (hardcoded UTC-4 breaks every November)

    # ── Account + weekly equity change ────────────────────────────────────────
    acct   = bot.alpaca_get("/v2/account")
    equity = _f(acct.get("equity"))
    cash   = _f(acct.get("cash"))

    try:
        hist = bot.alpaca_get("/v2/account/portfolio/history?period=1W&timeframe=1D")
    except Exception:
        hist = {}

    # ── Arm A and SPY between the SAME two dates (2026-12-04) ──────────────────
    # The old Arm A leg was eqs[0] -> eqs[-1] with the dates thrown away, and the SPY leg the last N
    # undated Yahoo closes. On 11-27 that set Arm A's Mon-to-Wed closes against five SPY sessions and
    # printed a decisive TRAILED (counting sessions alone, 32b76786, still pairs it with SPY's Tue-to-Fri
    # closes); and Monday's session was never in the Arm A leg at all (eqs[0] is Monday's
    # CLOSE; the week opens at base_value, last Friday's close). week_legs anchors both legs to
    # explicit dates and allows a verdict only for the full week.
    spy  = spy_closes_by_date()
    legs = week_legs(hist, spy, et)
    perf_lines, _wk_pct = _perf_lines(legs, _spy_week_pct(spy, et))

    # ── This week's filled orders ─────────────────────────────────────────────
    after = (et - timedelta(days=7)).strftime("%Y-%m-%dT00:00:00Z")
    try:
        orders = bot.alpaca_get(f"/v2/orders?status=closed&after={after}&limit=500&direction=asc")
        orders = orders if isinstance(orders, list) else []
    except Exception:
        orders = []
    filled = [o for o in orders if o.get("filled_at")]
    nbuy   = sum(1 for o in filled if o.get("side") == "buy")
    nsell  = sum(1 for o in filled if o.get("side") == "sell")

    # ── Open positions ────────────────────────────────────────────────────────
    try:
        positions = bot.alpaca_get("/v2/positions")
        positions = positions if isinstance(positions, list) else []
    except Exception:
        positions = []

    # ── Logged entry context (the "why") ──────────────────────────────────────
    log = []
    if os.path.exists("trade_log.jsonl"):
        with open("trade_log.jsonl", encoding="utf-8") as _lf:
            for line in _lf:
                try: log.append(json.loads(line))
                except Exception: pass
    wk_log    = [t for t in log if t.get("ts", "") >= (et - timedelta(days=7)).strftime("%Y-%m-%d")]
    log_buys  = [t for t in wk_log if t.get("side") == "buy"]
    meme_buys = [t for t in log_buys if t.get("meme")]
    buy_rsis  = [t["rsi"] for t in log_buys if "rsi" in t]

    # ── Build report ──────────────────────────────────────────────────────────
    L = [f"WEEKLY REVIEW - Alpaca bot ({bot.MODE})", f"Week ending {et.strftime('%Y-%m-%d')}", ""]
    L.append(f"Equity: ${equity:,.2f}   (cash ${cash:,.2f})")
    L += perf_lines
    L.append("")
    L.append(f"Trades this week: {len(filled)} filled ({nbuy} buys, {nsell} sells)")

    if positions:
        L.append(""); L.append("Open positions (unrealized):")
        for p in sorted(positions, key=lambda x: _f(x.get("unrealized_pl")), reverse=True):
            L.append(f"  {p.get('symbol'):6} ${_f(p.get('market_value')):>9,.2f}   "
                     f"{_f(p.get('unrealized_pl')):+7.2f}  ({_f(p.get('unrealized_plpc'))*100:+.1f}%)")

    if wk_log:
        L.append(""); L.append("Entry context (logged trades):")
        L.append(f"  logged buys: {len(log_buys)}  ·  meme-driven: {len(meme_buys)}")
        if buy_rsis:
            L.append(f"  avg buy RSI: {sum(buy_rsis)/len(buy_rsis):.1f}  "
                     f"(min {min(buy_rsis):.0f} / max {max(buy_rsis):.0f})")
        L.append("  → As more trades accumulate, this section will show which setups")
        L.append("    (RSI band, trend, meme vs not) actually produced winners.")

    # REALIZED gain/loss for tax tracking (Devon, 2026-09-29). The equity change above
    # includes unrealized paper P&L; only positions actually SOLD are taxable. Both arms,
    # one shared reader so every report prints the same numbers.
    try:
        import realized as _R
        L.append("")
        L.append("REALIZED GAIN/LOSS (sold positions only, unlike the equity change above):")
        L += ["  " + ln for ln in _R.repo_report_lines(a_block=bot.realized_for_run())]
    except Exception as _e:
        L.append("")
        L.append("Realized gain/loss totals UNAVAILABLE (%s)" % _e)

    if bot.MODE == "PAPER":
        L.append(""); L.append("(Paper account — validation run, not real money.)")

    report = "\n".join(L)
    print(report)
    bot.send_email(f"Weekly Review - Alpaca bot ({bot.MODE}) - {et.strftime('%b %d')}", report)


if __name__ == "__main__":
    main()
