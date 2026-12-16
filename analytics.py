import math
import numpy as np
import pandas as pd
from datetime import date

from config import ETF_LOOKTHROUGH, KNOWN_TICKER_META


# =====================================================================
# 1. AVERAGE COST BASIS (1-OP-1 MET TRADE REPUBLIC BUY-IN & MAX %)
# =====================================================================
def compute_acb_positions(transactions: list[dict], quotes: dict[str, dict | None], include_fees: bool = True) -> dict:
    ledgers: dict[str, dict] = {}
    dca_monthly: dict[str, dict[str, float]] = {}

    for tx in sorted(transactions, key=lambda x: (x["date"], x.get("id", 0))):
        tt = tx["tx_type"]
        if tt == "MIGRATION":
            continue
        t = tx["ticker"]
        shares = float(tx.get("shares", 0.0))
        amt = float(tx.get("amount_eur", 0.0))
        fee = float(tx.get("fee_eur", 0.0)) if include_fees else 0.0
        tax = float(tx.get("tax_eur", 0.0))
        a_cls = tx.get("asset_class", "STOCK")
        dt = tx["date"]

        if t not in ledgers:
            ledgers[t] = {
                "ticker": t,
                "isin": tx.get("isin", ""),
                "asset_class": a_cls,
                "shares": 0.0,
                "cost_basis_eur": 0.0,
                "total_bought_eur": 0.0,
                "total_sold_eur": 0.0,
                "realized_pnl_eur": 0.0,
                "dividends_gross_eur": 0.0,
                "dividends_net_eur": 0.0,
                "first_buy_date": dt,
            }

        L = ledgers[t]
        m_key = dt.strftime("%Y-%m")
        cat = "ETF" if a_cls == "FUND" else "Aandeel"

        if tt == "BUY":
            buy_cost = amt + fee
            L["shares"] += abs(shares)
            L["cost_basis_eur"] += buy_cost
            L["total_bought_eur"] += buy_cost
            dca_monthly.setdefault(m_key, {"ETF": 0.0, "Aandeel": 0.0})
            dca_monthly[m_key][cat] += buy_cost

        elif tt == "SELL":
            s_sold = abs(shares)
            proceeds = max(0.0, amt - fee)
            if L["shares"] > 1e-8:
                avg_cost = L["cost_basis_eur"] / L["shares"]
                effective_sold = min(s_sold, L["shares"])
                cost_removed = avg_cost * effective_sold
                L["shares"] = max(0.0, L["shares"] - s_sold)
                L["cost_basis_eur"] = max(0.0, L["cost_basis_eur"] - cost_removed)
                L["realized_pnl_eur"] += proceeds - cost_removed
            else:
                L["realized_pnl_eur"] += proceeds
            L["total_sold_eur"] += proceeds
            if L["shares"] < 1e-6:
                L["shares"] = 0.0
                L["cost_basis_eur"] = 0.0

        elif tt == "DIVIDEND":
            L["dividends_gross_eur"] += abs(amt)
            L["dividends_net_eur"] += max(0.0, abs(amt) - abs(tax))

        elif tt in ("SPLIT", "REVERSE_SPLIT"):
            L["shares"] = max(0.0, L["shares"] + shares)

    active_rows = []
    missing_price_tickers = []
    closed_realized_eur = 0.0
    total_realized_eur = 0.0
    total_dividends_eur = 0.0
    total_dividends_gross_eur = 0.0
    total_val_eur = 0.0
    total_open_cost_eur = 0.0
    total_net_invested_eur = 0.0
    total_day_eur = 0.0
    total_expected_div_eur = 0.0
    monthly_div = {m: 0.0 for m in range(1, 13)}
    upcoming_events = []

    for t, L in ledgers.items():
        q = quotes.get(t) or {}
        is_etf = (L["asset_class"] == "FUND") or (q.get("type") == "ETF") or (KNOWN_TICKER_META.get(t, {}).get("type") == "ETF")
        total_realized_eur += L["realized_pnl_eur"]
        total_dividends_eur += L["dividends_net_eur"]
        total_dividends_gross_eur += L["dividends_gross_eur"]
        total_net_invested_eur += (L["total_bought_eur"] - L["total_sold_eur"])

        if L["shares"] <= 1e-5:
            closed_realized_eur += L["realized_pnl_eur"] + L["dividends_net_eur"]
            continue

        price_eur = float(q.get("live_price_eur", 0.0))
        if price_eur <= 0.0:
            missing_price_tickers.append(t)

        prev_eur = float(q.get("prev_close_eur", price_eur))
        val_eur = L["shares"] * price_eur
        open_cost = L["cost_basis_eur"]
        avg_buy_in = open_cost / L["shares"] if L["shares"] > 0 else 0.0
        unrealized_eur = val_eur - open_cost
        unrealized_pct = (unrealized_eur / open_cost * 100.0) if open_cost > 0 else 0.0
        total_pnl_eur = unrealized_eur + L["realized_pnl_eur"] + L["dividends_net_eur"]
        day_eur = (price_eur - prev_eur) * L["shares"]

        eur_rate = float(q.get("eur_rate", 1.0))
        exp_div_eur = 0.0
        if q.get("div_months"):
            for dm in q["div_months"]:
                pay = float(dm["amount_native"]) * L["shares"] * eur_rate
                monthly_div[int(dm["month"])] += pay
                exp_div_eur += pay
        elif q.get("fallback_div_rate"):
            exp_div_eur = float(q["fallback_div_rate"]) * L["shares"] * eur_rate
        elif q.get("fallback_div_yield") and price_eur > 0:
            exp_div_eur = val_eur * float(q["fallback_div_yield"])

        yoc_pct = (exp_div_eur / open_cost * 100.0) if open_cost > 0 else 0.0
        if q.get("next_earnings"):
            upcoming_events.append({
                "Datum": q["next_earnings"],
                "Ticker": t,
                "Bedrijf": q.get("name", t),
                "Event": "📊 Kwartaalcijfers",
            })

        total_val_eur += val_eur
        total_open_cost_eur += open_cost
        total_day_eur += day_eur
        total_expected_div_eur += exp_div_eur

        active_rows.append({
            "Ticker": t,
            "Bron": q.get("quote_source", t),
            "Koers-tijd": q.get("quote_time", "Onbekend"),
            "ISIN": L["isin"],
            "Naam": q.get("name") or KNOWN_TICKER_META.get(t, {}).get("name", t),
            "Type": "ETF" if is_etf else "Aandeel",
            "Sector": q.get("sector") or KNOWN_TICKER_META.get(t, {}).get("sector", "Overig"),
            "Land": q.get("country") or KNOWN_TICKER_META.get(t, {}).get("country", "United States"),
            "Valuta": q.get("currency", "EUR"),
            "Aantal": round(L["shares"], 6),
            "Buy-in (€)": round(avg_buy_in, 2),
            "Open Inleg (€)": round(open_cost, 2),
            "Koers (€)": round(price_eur, 2),
            "Waarde (€)": round(val_eur, 2),
            "TR Koerswinst (€)": round(unrealized_eur, 2),
            "TR Winst (%)": round(unrealized_pct, 2),
            "Gerealiseerd (€)": round(L["realized_pnl_eur"], 2),
            "Ontv. Div (€)": round(L["dividends_net_eur"], 2),
            "Totaal P&L (€)": round(total_pnl_eur, 2),
            "Dag %": float(q.get("day_change_pct", 0.0)),
            "Dag (€)": round(day_eur, 2),
            "Verwacht Div/J (€)": round(exp_div_eur, 2),
            "YoC (%)": round(yoc_pct, 2),
            "Div CAGR (%)": float(q.get("div_cagr", 0.0)),
            "Beta": q.get("beta"),
            "Eerste Aankoop": L["first_buy_date"],
        })

    for row in active_rows:
        row["Weging (%)"] = round((row["Waarde (€)"] / total_val_eur * 100.0), 2) if total_val_eur > 0 else 0.0
    active_rows.sort(key=lambda r: r["Waarde (€)"], reverse=True)
    upcoming_events.sort(key=lambda e: e["Datum"])

    total_unrealized_eur = total_val_eur - total_open_cost_eur
    total_wealth_gain_eur = total_unrealized_eur + total_realized_eur + total_dividends_eur
    denom_net = total_net_invested_eur if total_net_invested_eur > 100 else total_open_cost_eur
    total_cum_return_pct = (total_wealth_gain_eur / denom_net * 100.0) if denom_net > 0 else 0.0

    return {
        "positions": active_rows,
        "missing_price_tickers": missing_price_tickers,
        "total_val_eur": total_val_eur,
        "total_open_cost_eur": total_open_cost_eur,
        "total_net_invested_eur": total_net_invested_eur,
        "total_unrealized_eur": total_unrealized_eur,
        "total_realized_eur": total_realized_eur,
        "closed_realized_eur": closed_realized_eur,
        "total_dividends_eur": total_dividends_eur,
        "total_dividends_gross_eur": total_dividends_gross_eur,
        "total_wealth_gain_eur": total_wealth_gain_eur,
        "total_cum_return_pct": round(total_cum_return_pct, 2),
        "total_day_eur": total_day_eur,
        "total_expected_div_eur": total_expected_div_eur,
        "monthly_div": monthly_div,
        "dca_monthly": dca_monthly,
        "upcoming_events": upcoming_events,
    }


# =====================================================================
# 2. XIRR & DIRECTE VERGELIJKING: JOUW LOSSE AANDELEN vs. JOUW EIGEN ETF'S
# =====================================================================
def solve_xirr_from_flows(flows: list[tuple[date, float]]) -> float | None:
    if len(flows) < 2:
        return None
    t0 = min(f[0] for f in flows)
    t_end = max(f[0] for f in flows)
    if (t_end - t0).days < 14:
        return None

    def _npv(rate: float) -> float:
        total = 0.0
        for dt, cf in flows:
            yrs = (dt - t0).days / 365.25
            total += cf / ((1.0 + rate) ** yrs)
        return total

    lo, hi = -0.95, 5.0
    f_lo, f_hi = _npv(lo), _npv(hi)
    if f_lo * f_hi > 0:
        return None

    for _ in range(80):
        mid = (lo + hi) / 2.0
        f_mid = _npv(mid)
        if abs(f_mid) < 1e-4:
            return round(mid * 100.0, 2)
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return round(((lo + hi) / 2.0) * 100.0, 2)


def compute_xirr(transactions: list[dict], current_value_eur: float, include_fees: bool = True) -> float | None:
    if not transactions or current_value_eur <= 0:
        return None

    flows: list[tuple[date, float]] = []
    for tx in transactions:
        tt = tx["tx_type"]
        amt = float(tx.get("amount_eur", 0.0))
        fee = float(tx.get("fee_eur", 0.0)) if include_fees else 0.0
        tax = float(tx.get("tax_eur", 0.0))
        dt = tx["date"]
        if tt == "BUY" and amt > 0:
            flows.append((dt, -(amt + fee)))
        elif tt == "SELL" and amt > 0:
            flows.append((dt, max(0.0, amt - fee)))
        elif tt == "DIVIDEND" and amt > 0:
            flows.append((dt, max(0.0, amt - tax)))

    if not flows:
        return None
    flows.append((date.today(), float(current_value_eur)))
    return solve_xirr_from_flows(flows)


def compute_stocks_vs_own_etfs(transactions: list[dict], quotes: dict[str, dict | None], include_fees: bool = True) -> dict:
    st_tx = [t for t in transactions if t.get("asset_class") != "FUND"]
    etf_tx = [t for t in transactions if t.get("asset_class") == "FUND"]
    st_acb = compute_acb_positions(st_tx, quotes, include_fees=include_fees)
    etf_acb = compute_acb_positions(etf_tx, quotes, include_fees=include_fees)
    st_xirr = compute_xirr(st_tx, st_acb["total_val_eur"], include_fees=include_fees)
    etf_xirr = compute_xirr(etf_tx, etf_acb["total_val_eur"], include_fees=include_fees)

    return {
        "stocks_val_eur": st_acb["total_val_eur"],
        "stocks_div_eur": st_acb["total_dividends_eur"],
        "stocks_net_inleg": st_acb["total_net_invested_eur"],
        "stocks_gain_eur": st_acb["total_wealth_gain_eur"],
        "stocks_cum_pct": st_acb["total_cum_return_pct"],
        "stocks_xirr": st_xirr,
        "etf_val_eur": etf_acb["total_val_eur"],
        "etf_net_inleg": etf_acb["total_net_invested_eur"],
        "etf_gain_eur": etf_acb["total_wealth_gain_eur"],
        "etf_cum_pct": etf_acb["total_cum_return_pct"],
        "etf_xirr": etf_xirr,
        "xirr_diff": round(st_xirr - etf_xirr, 2) if (st_xirr is not None and etf_xirr is not None) else None,
        "cum_diff": round(st_acb["total_cum_return_pct"] - etf_acb["total_cum_return_pct"], 2),
    }


# =====================================================================
# 3. 3-STAPS BENCHMARK (STANDAARD WEKELIJKSE DCA + TIMING + SELECTIE)
# =====================================================================
def _split_adjust_transactions_for_yahoo(transactions: list[dict]) -> list[dict]:
    by_ticker: dict[str, list[dict]] = {}
    for tx in transactions:
        if tx["tx_type"] == "MIGRATION":
            continue
        by_ticker.setdefault(tx["ticker"], []).append(dict(tx))

    adjusted: list[dict] = []
    for ticker, txs in by_ticker.items():
        txs.sort(key=lambda x: (x["date"], x.get("id", 0)))
        split_dates: dict[date, float] = {}
        for tx in txs:
            if tx["tx_type"] in ("SPLIT", "REVERSE_SPLIT"):
                split_dates[tx["date"]] = split_dates.get(tx["date"], 0.0) + float(tx.get("shares", 0.0))

        if not split_dates:
            adjusted.extend(txs)
            continue

        running_sh = 0.0
        ratios: list[tuple[date, float]] = []
        unique_days = sorted({tx["date"] for tx in txs})
        for d in unique_days:
            for tx in txs:
                if tx["date"] != d or tx["tx_type"] in ("SPLIT", "REVERSE_SPLIT"):
                    continue
                if tx["tx_type"] == "BUY":
                    running_sh += abs(float(tx.get("shares", 0.0)))
                elif tx["tx_type"] == "SELL":
                    running_sh = max(0.0, running_sh - abs(float(tx.get("shares", 0.0))))
            if d in split_dates:
                new_sh = max(0.0, running_sh + split_dates[d])
                if running_sh > 1e-6 and new_sh > 1e-6:
                    ratios.append((d, new_sh / running_sh))
                running_sh = new_sh

        for tx in txs:
            if tx["tx_type"] in ("SPLIT", "REVERSE_SPLIT"):
                continue
            if tx["tx_type"] in ("BUY", "SELL"):
                sh = float(tx.get("shares", 0.0))
                for sp_d, ratio in ratios:
                    if tx["date"] < sp_d:
                        sh *= ratio
                tx["shares"] = sh
            adjusted.append(tx)

    adjusted.sort(key=lambda x: (x["date"], x.get("id", 0)))
    return adjusted


def compute_historical_performance_and_benchmark(
    transactions: list[dict],
    hist_eur_df: pd.DataFrame,
    live_quotes: dict[str, dict | None] | None = None,
    benchmark_ticker: str = "WEBN.DE",
    scope: str = "ALL",
    risk_free_pct: float = 2.5,
) -> dict | None:
    """
    Berekent naast de zuivere Valuation-to-Valuation TWR twee heldere benchmarks:
      1. Standaard Vaste Wekelijkse DCA in benchmark (exact hetzelfde totale netto bedrag
         gelijkmatig elke maandag ingelegd -> erkent jouw dip-timing als echte skill).
      2. Variabele-Timing Benchmark (exact jouw eigen aan/verkoopdata in de ETF) voor de
         3-staps Performance Attributie: Passieve basis + Timing-skill + Aandelenselectie.
    """
    if not transactions or hist_eur_df.empty or benchmark_ticker not in hist_eur_df.columns:
        return None

    clean_tx = _split_adjust_transactions_for_yahoo(transactions)
    scoped_tx = [
        t for t in clean_tx
        if (scope == "ALL") or (scope == "STOCKS_ONLY" and t.get("asset_class") != "FUND")
    ]
    if not scoped_tx:
        return None

    prices_df = hist_eur_df.copy()
    last_idx = prices_df.index[-1]
    if live_quotes:
        for sym, q in live_quotes.items():
            if q and float(q.get("live_price_eur", 0.0)) > 0 and sym in prices_df.columns:
                prices_df.at[last_idx, sym] = float(q["live_price_eur"])

    idx = prices_df.index
    bm_series = prices_df[benchmark_ticker].ffill().bfill()
    tx_by_day: dict[pd.Timestamp, list[dict]] = {}
    for tx in scoped_tx:
        ts = pd.Timestamp(tx["date"])
        ts = idx[0] if ts < idx[0] else (idx[-1] if ts > idx[-1] else ts)
        tx_by_day.setdefault(ts, []).append(tx)

    holdings: dict[str, float] = {}
    fallback_cost: dict[str, float] = {}
    cum_div = 0.0
    cum_net_invested = 0.0
    var_bm_units = 0.0

    port_xirr_flows: list[tuple[date, float]] = []
    var_bm_xirr_flows: list[tuple[date, float]] = []

    dates, port_vals, var_bm_vals, net_inlegs, daily_twr_rets = [], [], [], [], []
    prev_pv = 0.0

    def _value_holdings(day_ts: pd.Timestamp) -> float:
        total = 0.0
        for t_sym, qty in holdings.items():
            if qty <= 1e-6:
                continue
            if t_sym in prices_df.columns and not pd.isna(prices_df.at[day_ts, t_sym]):
                total += qty * float(prices_df.at[day_ts, t_sym])
            else:
                total += fallback_cost.get(t_sym, 0.0)
        return total

    for d in idx:
        day_txs = tx_by_day.get(d, [])
        div_today = 0.0
        for tx in day_txs:
            if tx["tx_type"] == "DIVIDEND":
                div_today += max(0.0, abs(float(tx.get("amount_eur", 0.0))) - abs(float(tx.get("tax_eur", 0.0))))

        if prev_pv > 250.0:
            pv_old_at_today = _value_holdings(d)
            r_d = ((pv_old_at_today + div_today) / prev_pv) - 1.0
            if -0.35 < r_d < 0.35:
                daily_twr_rets.append(r_d)

        bm_p = float(bm_series.loc[d])
        for tx in day_txs:
            t = tx["ticker"]
            tt = tx["tx_type"]
            sh = float(tx.get("shares", 0.0))
            amt = float(tx.get("amount_eur", 0.0))
            fee = float(tx.get("fee_eur", 0.0))
            tax = float(tx.get("tax_eur", 0.0))
            tx_dt = tx["date"]

            if tt == "BUY":
                cost = amt + fee
                holdings[t] = holdings.get(t, 0.0) + abs(sh)
                fallback_cost[t] = fallback_cost.get(t, 0.0) + cost
                cum_net_invested += cost
                port_xirr_flows.append((tx_dt, -cost))
                var_bm_xirr_flows.append((tx_dt, -cost))
                if bm_p > 0:
                    var_bm_units += cost / bm_p
            elif tt == "SELL":
                proc = max(0.0, amt - fee)
                holdings[t] = max(0.0, holdings.get(t, 0.0) - abs(sh))
                fallback_cost[t] = max(0.0, fallback_cost.get(t, 0.0) - proc)
                cum_net_invested -= proc
                port_xirr_flows.append((tx_dt, proc))
                var_bm_xirr_flows.append((tx_dt, proc))
                if bm_p > 0:
                    var_bm_units = max(0.0, var_bm_units - (proc / bm_p))
            elif tt == "DIVIDEND":
                net_div = max(0.0, abs(amt) - abs(tax))
                cum_div += net_div
                port_xirr_flows.append((tx_dt, net_div))

        pv_eod = _value_holdings(d)
        prev_pv = pv_eod
        total_wealth_d = pv_eod + cum_div

        if cum_net_invested > 0 or total_wealth_d > 0:
            dates.append(d)
            port_vals.append(total_wealth_d)
            var_bm_vals.append(var_bm_units * bm_p)
            net_inlegs.append(cum_net_invested)

    if not dates:
        return None

    # Standaard Vaste Wekelijkse DCA in Benchmark (zelfde start->eind & exact zelfde totaal netto inleg)
    total_net_final = float(net_inlegs[-1])
    first_active_d, last_active_d = dates[0], dates[-1]
    weekly_days = pd.date_range(first_active_d, last_active_d, freq="W-MON")
    if len(weekly_days) == 0:
        weekly_days = pd.DatetimeIndex([first_active_d])
    wk_set = set(weekly_days)
    weekly_amt = total_net_final / len(weekly_days) if total_net_final > 0 else 0.0

    const_units = 0.0
    const_bm_vals = []
    const_xirr_flows: list[tuple[date, float]] = []
    for d in dates:
        bm_p = float(bm_series.loc[d])
        if d in wk_set and weekly_amt > 0 and bm_p > 0:
            const_units += weekly_amt / bm_p
            const_xirr_flows.append((d.date(), -weekly_amt))
        const_bm_vals.append(const_units * bm_p)

    df_curve = pd.DataFrame({
        "Datum": dates,
        "Netto Inleg (€)": net_inlegs,
        "Vaste Wekelijkse ETF (€)": const_bm_vals,
        "ETF met Jouw Timing (€)": var_bm_vals,
        "Jouw Portefeuille (€)": port_vals,
    })

    end_d = last_active_d.date()
    port_brokerage_eur = max(0.0, float(port_vals[-1]) - cum_div)
    port_final_eur = float(port_vals[-1])
    const_bm_final_eur = float(const_bm_vals[-1])
    var_bm_final_eur = float(var_bm_vals[-1])

    port_xirr_pct = solve_xirr_from_flows(port_xirr_flows + [(end_d, port_brokerage_eur)])
    const_bm_xirr_pct = solve_xirr_from_flows(const_xirr_flows + [(end_d, const_bm_final_eur)])
    var_bm_xirr_pct = solve_xirr_from_flows(var_bm_xirr_flows + [(end_d, var_bm_final_eur)])

    denom = total_net_final if total_net_final > 100 else 1.0
    port_cum_pct = round(((port_final_eur - total_net_final) / denom) * 100.0, 2)
    const_bm_cum_pct = round(((const_bm_final_eur - total_net_final) / denom) * 100.0, 2)
    var_bm_cum_pct = round(((var_bm_final_eur - total_net_final) / denom) * 100.0, 2)

    timing_eur = round(var_bm_final_eur - const_bm_final_eur, 0)
    timing_pct = round(var_bm_cum_pct - const_bm_cum_pct, 2)
    selection_eur = round(port_final_eur - var_bm_final_eur, 0)
    selection_pct = round(port_cum_pct - var_bm_cum_pct, 2)
    total_vs_const_eur = round(port_final_eur - const_bm_final_eur, 0)
    total_vs_const_pct = round(port_cum_pct - const_bm_cum_pct, 2)
    xirr_vs_const_pct = round(port_xirr_pct - const_bm_xirr_pct, 2) if (port_xirr_pct is not None and const_bm_xirr_pct is not None) else None

    r_arr = np.array(daily_twr_rets, dtype=float)
    if len(r_arr) >= 10:
        cum_twr_curve = np.cumprod(1.0 + r_arr)
        twr_total_pct = (cum_twr_curve[-1] - 1.0) * 100.0
        peaks = np.maximum.accumulate(cum_twr_curve)
        drawdowns = (cum_twr_curve - peaks) / peaks
        max_dd_pct = float(drawdowns.min() * 100.0)

        ann_vol = float(np.std(r_arr, ddof=1) * math.sqrt(252) * 100.0)
        ann_ret = float(((cum_twr_curve[-1]) ** (252.0 / len(r_arr)) - 1.0) * 100.0)
        sharpe = (ann_ret - risk_free_pct) / ann_vol if ann_vol > 0.1 else 0.0

        downside = r_arr[r_arr < 0]
        down_vol = float(np.std(downside, ddof=1) * math.sqrt(252) * 100.0) if len(downside) > 2 else ann_vol
        sortino = (ann_ret - risk_free_pct) / down_vol if down_vol > 0.1 else 0.0
    else:
        twr_total_pct = max_dd_pct = ann_vol = ann_ret = sharpe = sortino = 0.0

    bm_window = bm_series.loc[first_active_d:last_active_d]
    bm_twr_pct = ((float(bm_window.iloc[-1]) / float(bm_window.iloc[0])) - 1.0) * 100.0 if float(bm_window.iloc[0]) > 0 else 0.0
    bm_peaks = bm_window.cummax()
    bm_max_dd_pct = float(((bm_window - bm_peaks) / bm_peaks).min() * 100.0) if not bm_window.empty else -15.0
    bm_rets = bm_window.pct_change().dropna()
    bm_vol_pct = float(bm_rets.std(ddof=1) * math.sqrt(252) * 100.0) if len(bm_rets) > 10 else 15.0

    return {
        "df": df_curve,
        "weekly_amt_eur": round(weekly_amt, 0),
        "n_weeks": len(weekly_days),
        "port_brokerage_eur": round(port_brokerage_eur, 2),
        "cum_div_eur": round(cum_div, 2),
        "port_final_eur": round(port_final_eur, 2),
        "const_bm_final_eur": round(const_bm_final_eur, 2),
        "var_bm_final_eur": round(var_bm_final_eur, 2),
        "net_inleg_eur": round(total_net_final, 2),
        "port_cum_pct": port_cum_pct,
        "const_bm_cum_pct": const_bm_cum_pct,
        "var_bm_cum_pct": var_bm_cum_pct,
        "timing_eur": timing_eur,
        "timing_pct": timing_pct,
        "selection_eur": selection_eur,
        "selection_pct": selection_pct,
        "total_vs_const_eur": total_vs_const_eur,
        "total_vs_const_pct": total_vs_const_pct,
        "port_xirr_pct": port_xirr_pct,
        "const_bm_xirr_pct": const_bm_xirr_pct,
        "var_bm_xirr_pct": var_bm_xirr_pct,
        "xirr_vs_const_pct": xirr_vs_const_pct,
        "twr_total_pct": round(twr_total_pct, 2),
        "bm_twr_pct": round(bm_twr_pct, 2),
        "twr_alpha_pct": round(twr_total_pct - bm_twr_pct, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "bm_max_dd_pct": round(bm_max_dd_pct, 2),
        "volatility_pct": round(ann_vol, 2),
        "bm_vol_pct": round(bm_vol_pct, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
    }


# =====================================================================
# 4. PORTFOLIO RATING SCORECARD (0-10 + STERREN + PEER PERSPECTIEF)
# =====================================================================
def compute_portfolio_rating(
    positions: list[dict],
    bm_res: dict,
    regions: dict,
    sectors: dict,
    clusters: list[dict],
    dca_monthly: dict,
    target_etf_pct: float = 25.0,
    max_cap_pct: float = 10.0,
) -> dict:
    # 1. Rendement & Alpha (30%): jouw XIRR vs vaste wekelijkse ETF + langjarig wereldgemiddelde (8,5%)
    xirr = bm_res.get("port_xirr_pct") or 0.0
    xirr_alpha = bm_res.get("xirr_vs_const_pct") or 0.0
    s_ret = 6.5
    s_ret += max(-3.0, min(2.5, xirr_alpha * 0.65))
    s_ret += max(-1.5, min(1.5, (xirr - 8.5) * 0.25))
    s_ret = round(max(1.0, min(10.0, s_ret)), 1)

    # 2. Risico-efficiëntie (20%): Sharpe + Max Drawdown t.o.v. benchmark
    sharpe = float(bm_res.get("sharpe", 0.0))
    dd_diff = abs(float(bm_res.get("max_drawdown_pct", -15.0))) - abs(float(bm_res.get("bm_max_dd_pct", -15.0)))
    s_risk = 5.5
    s_risk += 2.5 if sharpe >= 1.2 else 1.8 if sharpe >= 0.8 else 0.8 if sharpe >= 0.5 else -1.0
    s_risk += 1.5 if dd_diff <= -2.0 else 0.8 if dd_diff <= 2.0 else -0.8 if dd_diff <= 6.0 else -2.0
    s_risk = round(max(1.0, min(10.0, s_risk)), 1)

    # 3. Timing & DCA-Discipline (15%): Timing-Alpha + regelmaat van inleggen
    t_pct = float(bm_res.get("timing_pct", 0.0))
    n_active_months = len(dca_monthly)
    s_tim = 6.0
    s_tim += 2.5 if t_pct >= 3.0 else 1.5 if t_pct >= 1.0 else 0.5 if t_pct >= 0.0 else -1.5
    s_tim += 1.5 if n_active_months >= 12 else 0.8 if n_active_months >= 6 else 0.0
    s_tim = round(max(1.0, min(10.0, s_tim)), 1)

    # 4. Spreiding & Concentratie (20%): 10%-cap, Core-ETF balans, Look-Through HHI & correlatie-clusters
    total_v = sum(p["Waarde (€)"] for p in positions) or 1.0
    etf_pct = sum(p["Waarde (€)"] for p in positions if p["Type"] == "ETF") / total_v * 100.0
    over_cap_n = sum(1 for p in positions if p["Type"] == "Aandeel" and p["Weging (%)"] > max_cap_pct)
    sec_tot = sum(sectors.values()) or 1.0
    sec_hhi = sum((v / sec_tot) ** 2 for v in sectors.values())
    s_div = 9.0
    s_div -= over_cap_n * 1.1
    s_div -= min(2.0, abs(etf_pct - target_etf_pct) * 0.08)
    s_div -= max(0.0, (sec_hhi - 0.22) * 10.0)
    s_div -= min(2.0, len(clusters) * 0.35)
    s_div = round(max(1.0, min(10.0, s_div)), 1)

    # 5. Portefeuille-balans & Kwaliteit (15%): Beta-beheersing & aandeel winstgevende posities
    beta_pos = [p for p in positions if p.get("Beta") is not None and p["Waarde (€)"] > 0]
    w_beta = (sum(p["Beta"] * p["Waarde (€)"] for p in beta_pos) / sum(p["Waarde (€)"] for p in beta_pos)) if beta_pos else 1.0
    win_share = sum(p["Waarde (€)"] for p in positions if p["Totaal P&L (€)"] > 0) / total_v
    s_qual = 6.5
    s_qual += 1.5 if (0.85 <= w_beta <= 1.18) else 0.5 if (0.70 <= w_beta <= 1.35) else -1.0
    s_qual += 1.8 if win_share >= 0.70 else 1.0 if win_share >= 0.55 else -0.5
    s_qual = round(max(1.0, min(10.0, s_qual)), 1)

    total = round((s_ret * 0.30) + (s_risk * 0.20) + (s_tim * 0.15) + (s_div * 0.20) + (s_qual * 0.15), 1)
    stars_n = max(1, min(5, int(round(total / 2.0))))
    stars = "★" * stars_n + "☆" * (5 - stars_n)
    verdict = (
        "Uitstekend (Top-deciel)" if total >= 8.2
        else "Sterk (Bovengemiddeld)" if total >= 7.2
        else "Degelijk (Marktconform)" if total >= 6.0
        else "Aandacht vereist"
    )

    bm_xirr = bm_res.get("const_bm_xirr_pct") or 0.0
    dalbar_est = round(bm_xirr - 3.5, 1)
    spiva_est = round(bm_xirr - 1.2, 1)

    peer_rows = [
        {
            "Referentie / Peer": "🏆 Jouw Portefeuille (Actueel)",
            "Rendement (p/jr)": f"{xirr:+.1f}%",
            "Max Drawdown": f"{bm_res['max_drawdown_pct']:.1f}%",
            "Sharpe": f"{sharpe:.2f}",
            "Perspectief": f"Rapportcijfer {total}/10 ({verdict})",
        },
        {
            "Referentie / Peer": "🌍 Standaard Vaste Wekelijkse ETF",
            "Rendement (p/jr)": f"{bm_xirr:+.1f}%",
            "Max Drawdown": f"{bm_res['bm_max_dd_pct']:.1f}%",
            "Sharpe": "ca. 0.75",
            "Perspectief": f"Jouw voorsprong: {xirr_alpha:+.1f}%/jr (incl. dip-timing)",
        },
        {
            "Referentie / Peer": "👤 Gem. Particuliere Belegger (DALBAR)",
            "Rendement (p/jr)": f"ca. {dalbar_est:+.1f}%",
            "Max Drawdown": "Hoger door paniek",
            "Sharpe": "ca. 0.35",
            "Perspectief": "Blijft historisch ca. 3,5%/jr achter door emotionele timing",
        },
        {
            "Referentie / Peer": "🏦 Actieve Aandelenfondsen (SPIVA)",
            "Rendement (p/jr)": f"ca. {spiva_est:+.1f}%",
            "Max Drawdown": "Marktconform",
            "Sharpe": "ca. 0.55",
            "Perspectief": ">85% van professionele fondsen verslaat de index niet na kosten",
        },
        {
            "Referentie / Peer": "📚 MSCI World Historisch (50 jaar)",
            "Rendement (p/jr)": "+8.5% / jr",
            "Max Drawdown": "ca. -34% (crises)",
            "Sharpe": "0.45 – 0.55",
            "Perspectief": "Langjarig nominaal gemiddelde in EUR (volatiliteit ca. 15%/jr)",
        },
    ]

    return {
        "total": total,
        "stars": stars,
        "verdict": verdict,
        "w_beta": round(w_beta, 2),
        "pillars": {
            "Rendement & Alpha (30%)": s_ret,
            "Risico-efficiëntie (20%)": s_risk,
            "Timing & DCA-Discipline (15%)": s_tim,
            "Spreiding & Concentratie (20%)": s_div,
            "Balans & Kwaliteit (15%)": s_qual,
        },
        "peers": peer_rows,
    }


# =====================================================================
# 5. LOOK-THROUGH ALLOCATIE, VALUTA-EXPOSURE & CORRELATIE-CLUSTERS
# =====================================================================
def compute_lookthrough_allocations(positions: list[dict]) -> tuple[dict, dict, dict]:
    regions, sectors, currencies = {}, {}, {}
    etf_prof = ETF_LOOKTHROUGH["DEFAULT_WORLD"]

    def _map_country_to_region(cnt: str) -> str:
        if cnt == "United States":
            return "United States"
        if cnt in ("Netherlands", "Germany", "Denmark", "Spain", "France", "United Kingdom", "Switzerland"):
            return "Europe"
        if cnt in ("China", "South Korea", "Singapore", "Taiwan", "India"):
            return "China & EM Asia"
        if cnt == "Japan":
            return "Japan"
        return "Overig Wereld"

    for p in positions:
        val = float(p["Waarde (€)"])
        if val <= 0:
            continue
        if p["Type"] == "ETF":
            for r_k, w in etf_prof["regions"].items():
                regions[r_k] = regions.get(r_k, 0.0) + val * w
            for s_k, w in etf_prof["sectors"].items():
                sectors[s_k] = sectors.get(s_k, 0.0) + val * w
            for c_k, w in etf_prof["currencies"].items():
                currencies[c_k] = currencies.get(c_k, 0.0) + val * w
        else:
            reg = _map_country_to_region(p["Land"])
            regions[reg] = regions.get(reg, 0.0) + val
            sec = p["Sector"]
            sectors[sec] = sectors.get(sec, 0.0) + val
            cur = p["Valuta"]
            currencies[cur] = currencies.get(cur, 0.0) + val

    return regions, sectors, currencies


def compute_correlation_clusters(hist_eur_df: pd.DataFrame, top_tickers: list[str], threshold: float = 0.72) -> tuple[pd.DataFrame | None, list[dict]]:
    cols = [t for t in top_tickers if t in hist_eur_df.columns]
    if len(cols) < 2:
        return None, []
    sub = hist_eur_df[cols].tail(252).pct_change().dropna(how="all")
    corr = sub.corr()
    clusters = []
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            v = float(corr.iloc[i, j])
            if not math.isnan(v) and v >= threshold:
                clusters.append({"Paar": f"{cols[i]} ↔ {cols[j]}", "Correlatie": round(v, 2)})
    clusters.sort(key=lambda x: x["Correlatie"], reverse=True)
    return corr, clusters


# =====================================================================
# 6. WEKELIJKSE DCA- & HERBALANCERINGS-ASSISTENT
# =====================================================================
def compute_dca_plan(
    positions: list[dict],
    deposit_eur: float,
    target_etf_pct: float = 25.0,
    max_cap_pct: float = 10.0,
    wishlist_in_zone: list[dict] | None = None,
) -> dict:
    total_now = sum(p["Waarde (€)"] for p in positions)
    total_after = total_now + deposit_eur
    etf_now = sum(p["Waarde (€)"] for p in positions if p["Type"] == "ETF")
    curr_etf_pct = (etf_now / total_now * 100.0) if total_now > 0 else 0.0

    target_etf_eur_after = total_after * (target_etf_pct / 100.0)
    etf_gap = target_etf_eur_after - etf_now
    recommended_etf_eur = round(max(0.0, min(deposit_eur, etf_gap)), 0)
    recommended_stocks_eur = round(max(0.0, deposit_eur - recommended_etf_eur), 0)

    over_cap = []
    room_candidates = []
    for p in positions:
        if p["Type"] != "Aandeel":
            continue
        cap_eur = total_after * (max_cap_pct / 100.0)
        room = cap_eur - p["Waarde (€)"]
        if p["Weging (%)"] > max_cap_pct:
            over_cap.append({
                "Ticker": p["Ticker"],
                "Naam": p["Naam"],
                "Weging (%)": p["Weging (%)"],
                "Te veel (€)": round(p["Waarde (€)"] - (total_now * max_cap_pct / 100.0), 0),
            })
        elif room > 25:
            room_candidates.append({
                "Ticker": p["Ticker"],
                "Naam": p["Naam"],
                "Weging (%)": p["Weging (%)"],
                "Ruimte tot Cap (€)": round(room, 0),
                "TR Winst (%)": p["TR Winst (%)"],
            })

    room_candidates.sort(key=lambda x: x["Weging (%)"])

    return {
        "curr_etf_pct": round(curr_etf_pct, 1),
        "target_etf_pct": target_etf_pct,
        "recommended_etf_eur": recommended_etf_eur,
        "recommended_stocks_eur": recommended_stocks_eur,
        "over_cap": over_cap,
        "candidates": room_candidates[:6],
        "wishlist_hits": wishlist_in_zone or [],
    }


# =====================================================================
# 7. EERLIJKE QUALITY SCORECARD (GEEN KUNSTMATIGE 5.0) & REVERSE-DCF
# =====================================================================
def compute_quality_scorecard(fund: dict) -> dict:
    m = fund.get("metrics", {})

    def _val(k):
        return m.get(k, (None, "N/A"))[0]

    coverage_count = sum(1 for v, _ in m.values() if v is not None)
    coverage_total = len(m)

    p_prof, p_prof_n = 0.0, 0
    roic, fcf_m, margin = _val("roic"), _val("fcf_margin"), _val("margin")
    if roic is not None:
        p_prof += 10.0 if roic >= 20 else 8.0 if roic >= 14 else 6.0 if roic >= 8 else 3.0
        p_prof_n += 1
    if fcf_m is not None:
        p_prof += 10.0 if fcf_m >= 20 else 8.0 if fcf_m >= 12 else 5.5 if fcf_m >= 5 else 2.5
        p_prof_n += 1
    if margin is not None:
        p_prof += 9.5 if margin >= 20 else 7.5 if margin >= 12 else 5.0 if margin >= 5 else 2.5
        p_prof_n += 1
    score_prof = round(p_prof / p_prof_n, 1) if p_prof_n else None

    p_bal, p_bal_n = 0.0, 0
    nd_eb, ic, cr = _val("net_debt_ebitda"), _val("interest_coverage"), _val("cr")
    if nd_eb is not None:
        p_bal += 10.0 if nd_eb <= 0.0 else 8.5 if nd_eb <= 1.5 else 6.0 if nd_eb <= 3.0 else 2.5
        p_bal_n += 1
    if ic is not None:
        p_bal += 10.0 if ic >= 15 else 8.0 if ic >= 6 else 5.0 if ic >= 2.5 else 2.0
        p_bal_n += 1
    if cr is not None:
        p_bal += 9.0 if cr >= 1.5 else 6.5 if cr >= 1.0 else 3.0
        p_bal_n += 1
    score_bal = round(p_bal / p_bal_n, 1) if p_bal_n else None

    p_gro, p_gro_n = 0.0, 0
    for g in (fund.get("rev_cagr_3y"), fund.get("fcf_cagr_3y"), fund.get("eps_next_5y")):
        if g is not None:
            p_gro += 10.0 if g >= 18 else 8.0 if g >= 10 else 6.0 if g >= 4 else 3.0
            p_gro_n += 1
    score_gro = round(p_gro / p_gro_n, 1) if p_gro_n else None

    p_val, p_val_n = 0.0, 0
    fy, fpe = _val("fcf_yield"), _val("forward_pe") or _val("pe")
    if fy is not None:
        p_val += 9.5 if fy >= 5.5 else 7.5 if fy >= 3.5 else 5.5 if fy >= 2.0 else 3.0
        p_val_n += 1
    if fpe is not None and fpe > 0:
        p_val += 9.5 if fpe <= 15 else 7.5 if fpe <= 24 else 5.5 if fpe <= 35 else 3.0
        p_val_n += 1
    score_val = round(p_val / p_val_n, 1) if p_val_n else None

    weighted = [
        (score_prof, 0.35),
        (score_bal, 0.20),
        (score_gro, 0.25),
        (score_val, 0.20),
    ]
    avail = [(s, w) for s, w in weighted if s is not None]
    total = round(sum(s * w for s, w in avail) / sum(w for _, w in avail), 1) if avail else 5.0

    return {
        "total": total,
        "coverage_count": coverage_count,
        "coverage_total": coverage_total,
        "pillars": {
            "Winstgevendheid & Moat": score_prof,
            "Balans & Veiligheid": score_bal,
            "Groei (Omzet/FCF)": score_gro,
            "Waardering": score_val,
        },
    }


def compute_reverse_dcf(
    market_cap: float | None,
    fcf_latest: float | None,
    discount_rate_pct: float = 10.0,
    terminal_multiple: float = 18.0,
    years: int = 10,
) -> float | None:
    if not market_cap or not fcf_latest or market_cap <= 0 or fcf_latest <= 0:
        return None
    r = discount_rate_pct / 100.0

    def _pv(g: float) -> float:
        pv_sum = 0.0
        fcf_t = fcf_latest
        for t in range(1, years + 1):
            fcf_t *= (1.0 + g)
            pv_sum += fcf_t / ((1.0 + r) ** t)
        term_val = (fcf_t * terminal_multiple) / ((1.0 + r) ** years)
        return pv_sum + term_val

    lo, hi = -0.35, 0.75
    if _pv(lo) > market_cap:
        return round(lo * 100.0, 1)
    if _pv(hi) < market_cap:
        return round(hi * 100.0, 1)

    for _ in range(60):
        mid = (lo + hi) / 2.0
        if _pv(mid) < market_cap:
            lo = mid
        else:
            hi = mid
    return round(((lo + hi) / 2.0) * 100.0, 1)


def compute_sensitivity_matrix(market_cap: float | None, fcf_latest: float | None, years: int = 10) -> pd.DataFrame | None:
    if not market_cap or not fcf_latest or market_cap <= 0 or fcf_latest <= 0:
        return None
    rates = [8.0, 9.0, 10.0, 11.0, 12.0]
    multiples = [12.0, 15.0, 18.0, 22.0, 25.0]
    rows = []
    for r in rates:
        row = {"Vereist Rendement": f"{r:.0f}%"}
        for m in multiples:
            g = compute_reverse_dcf(market_cap, fcf_latest, discount_rate_pct=r, terminal_multiple=m, years=years)
            row[f"Exit {m:.0f}x FCF"] = f"{g:+.1f}%/jr" if g is not None else "N/A"
        rows.append(row)
    return pd.DataFrame(rows)
