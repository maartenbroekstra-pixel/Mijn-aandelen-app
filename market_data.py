import re
import requests
import numpy as np
import pandas as pd
import yfinance as yf
import streamlit as st
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import (
    EU_TO_US_MAP,
    FALLBACK_EUR_RATES,
    FINVIZ_URL,
    HEADERS,
    KNOWN_TICKER_META,
    TICKER_TO_EUR_XETRA,
    YAHOO_SEARCH_URL,
)


def infer_currency_from_ticker(ticker: str) -> str:
    t = str(ticker or "").strip().upper()
    if t.endswith(".CO"):
        return "DKK"
    if t.endswith((".AS", ".DE", ".PA", ".MC", ".MI", ".BR", ".F", ".DU")):
        return "EUR"
    if t.endswith(".L"):
        return "GBP"
    if t.endswith(".SW"):
        return "CHF"
    if t.endswith(".HK"):
        return "HKD"
    return "USD"


def resolve_us_equivalent(ticker: str) -> str | None:
    if not ticker:
        return None
    t_up = ticker.strip().upper()
    if t_up in EU_TO_US_MAP:
        return EU_TO_US_MAP[t_up]
    if "." not in t_up and "-" not in t_up:
        return t_up
    return None


def resolve_sector_country(ticker: str, info_dict: dict, is_etf: bool = False) -> tuple[str, str]:
    known = KNOWN_TICKER_META.get(ticker, {})
    if not known and ticker in EU_TO_US_MAP:
        known = KNOWN_TICKER_META.get(EU_TO_US_MAP[ticker], {})

    sec = info_dict.get("sector") or info_dict.get("category") or known.get("sector")
    cnt = info_dict.get("country") or known.get("country")

    if is_etf:
        return ("Wereld ETF", "Wereldwijd")

    if not sec or sec == "Onbekend":
        sec = "Overig"
    if not cnt or cnt == "Onbekend":
        if ticker.endswith(".AS"):
            cnt = "Netherlands"
        elif ticker.endswith((".DE", ".F", ".DU")):
            cnt = "Germany"
        elif ticker.endswith(".CO"):
            cnt = "Denmark"
        elif ticker.endswith(".PA"):
            cnt = "France"
        elif ticker.endswith(".MC"):
            cnt = "Spain"
        elif ticker.endswith(".L"):
            cnt = "United Kingdom"
        else:
            cnt = "United States"
    return sec, cnt


# =====================================================================
# 1. LIVE & HISTORISCHE VALUTA (EUR-BASIS)
# =====================================================================
@st.cache_data(ttl=600, show_spinner=False)
def get_currency_rate(from_curr: str, to_curr: str = "EUR") -> float:
    if not from_curr:
        return 1.0
    fc = str(from_curr).strip()
    factor = 0.01 if fc in ("GBp", "GBX") else 1.0
    fc_up = "GBP" if factor < 1.0 else fc.upper()
    tc_up = str(to_curr).strip().upper()
    if fc_up == tc_up:
        return 1.0 * factor

    for pair, invert in ((f"{tc_up}{fc_up}=X", True), (f"{fc_up}{tc_up}=X", False)):
        try:
            h = yf.Ticker(pair).history(period="5d")
            if h is not None and not h.empty:
                v = float(h["Close"].dropna().iloc[-1])
                if v > 0:
                    return ((1.0 / v) if invert else v) * factor
        except Exception:
            continue

    return (FALLBACK_EUR_RATES.get(fc_up, 1.0) / FALLBACK_EUR_RATES.get(tc_up, 1.0)) * factor


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_historical_prices_and_fx(tickers_tuple: tuple[str, ...], start_date_str: str) -> tuple[pd.DataFrame, dict[str, pd.Series]]:
    tickers = [t for t in dict.fromkeys(tickers_tuple) if t]
    if not tickers:
        return pd.DataFrame(), {}

    currencies = {infer_currency_from_ticker(t) for t in tickers}
    fx_pairs = [f"EUR{c}=X" for c in currencies if c != "EUR"]
    all_symbols = list(dict.fromkeys(tickers + fx_pairs))

    try:
        raw = yf.download(
            all_symbols,
            start=start_date_str,
            auto_adjust=False,
            progress=False,
            threads=True,
            group_by="ticker",
        )
    except Exception:
        return pd.DataFrame(), {}

    if raw is None or raw.empty:
        return pd.DataFrame(), {}

    def _extract_close(sym: str) -> pd.Series | None:
        try:
            if isinstance(raw.columns, pd.MultiIndex):
                if sym in raw.columns.get_level_values(0):
                    s = raw[sym]["Close"].dropna()
                else:
                    return None
            else:
                s = raw["Close"].dropna() if len(all_symbols) == 1 else None
            if s is None or s.empty:
                return None
            s = s.copy()
            if getattr(s.index, "tz", None) is not None:
                s.index = s.index.tz_localize(None)
            s.index = s.index.floor("D")
            return s[~s.index.duplicated(keep="last")]
        except Exception:
            return None

    start_ts = pd.Timestamp(start_date_str)
    end_ts = pd.Timestamp(datetime.now().date())
    full_idx = pd.date_range(start=start_ts, end=end_ts, freq="D")

    fx_to_eur: dict[str, pd.Series] = {"EUR": pd.Series(1.0, index=full_idx)}
    for c in currencies:
        if c == "EUR":
            continue
        pair = f"EUR{c}=X"
        s_fx = _extract_close(pair)
        if s_fx is not None and not s_fx.empty:
            eur_per_unit = (1.0 / s_fx.replace(0, np.nan)).reindex(full_idx).ffill().bfill()
            fx_to_eur[c] = eur_per_unit.fillna(FALLBACK_EUR_RATES.get(c, 1.0))
        else:
            fx_to_eur[c] = pd.Series(get_currency_rate(c, "EUR"), index=full_idx)

    eur_prices = {}
    for t in tickers:
        s_p = _extract_close(t)
        if s_p is None or s_p.empty:
            continue
        c = infer_currency_from_ticker(t)
        if c == "GBP" and float(s_p.iloc[-1]) > 500:
            s_p = s_p / 100.0
        aligned_p = s_p.reindex(full_idx).ffill().bfill()
        eur_prices[t] = aligned_p * fx_to_eur[c]

    return pd.DataFrame(eur_prices, index=full_idx), fx_to_eur


# =====================================================================
# 2. BATCH LIVE QUOTES (MET OPTIONELE XETRA/EUR-VOORKEUR + FALLBACK)
# =====================================================================
def _calc_div_cagr(divs: pd.Series) -> float:
    try:
        if divs is None or divs.empty:
            return 0.0
        d = divs.copy()
        if d.index.tz is not None:
            d.index = d.index.tz_localize(None)
        yearly = d.resample("YE").sum()
        yearly = yearly[yearly > 0]
        if len(yearly) >= 4:
            return float((((yearly.iloc[-1] / yearly.iloc[-4]) ** (1.0 / 3.0)) - 1.0) * 100.0)
    except Exception:
        pass
    return 0.0


def _try_fetch_xetra_eur_quote(eur_ticker: str) -> tuple[float | None, float | None]:
    """Haalt directe Europese EUR-koers op (zoals Trade Republic / Xetra) met strikte versheidscheck."""
    try:
        tk_eu = yf.Ticker(eur_ticker)
        fi = tk_eu.fast_info
        p = getattr(fi, "last_price", None)
        prev = getattr(fi, "previous_close", None)
        curr = getattr(fi, "currency", None)
        if p and float(p) > 0 and (curr is None or str(curr).upper() == "EUR"):
            return float(p), float(prev) if prev else float(p)
        h = tk_eu.history(period="5d")
        if h is not None and not h.empty:
            last_dt = h.index[-1]
            if getattr(last_dt, "tzinfo", None) is not None:
                last_dt = last_dt.tz_localize(None)
            # Alleen accepteren als de Duitse notering recent verhandeld is (max 4 dagen oud)
            if (datetime.now() - last_dt.to_pydatetime()).days <= 4:
                p_h = float(h["Close"].iloc[-1])
                prev_h = float(h["Close"].iloc[-2]) if len(h) > 1 else p_h
                if p_h > 0:
                    return p_h, prev_h
    except Exception:
        pass
    return None, None


def _fetch_single_quote(ticker: str, prefer_eur_xetra: bool = True) -> dict | None:
    try:
        tk = yf.Ticker(ticker)
        info = {}
        try:
            info = tk.info or {}
        except Exception:
            info = {}

        us_eq = resolve_us_equivalent(ticker)
        if us_eq and us_eq != ticker and (not info.get("sector") or info.get("beta") is None):
            try:
                us_info = yf.Ticker(us_eq).info or {}
                for k in ("sector", "country", "beta", "trailingAnnualDividendYield", "dividendYield"):
                    if info.get(k) is None and us_info.get(k) is not None:
                        info[k] = us_info[k]
            except Exception:
                pass

        fi_price = fi_prev = fi_curr = None
        try:
            fi = tk.fast_info
            fi_price = getattr(fi, "last_price", None)
            fi_prev = getattr(fi, "previous_close", None)
            fi_curr = getattr(fi, "currency", None)
        except Exception:
            pass

        price = info.get("currentPrice") or info.get("regularMarketPrice") or fi_price or info.get("regularMarketPreviousClose")
        prev_close = info.get("regularMarketPreviousClose") or fi_prev

        if not price:
            h = tk.history(period="5d")
            if h is not None and not h.empty:
                price = float(h["Close"].iloc[-1])
                prev_close = float(h["Close"].iloc[-2]) if len(h) > 1 else price
        if not price:
            return None

        raw_curr = info.get("currency") or fi_curr or infer_currency_from_ticker(ticker)
        if raw_curr in ("GBp", "GBX"):
            price = float(price) / 100.0
            if prev_close:
                prev_close = float(prev_close) / 100.0
            raw_curr = "GBP"

        eur_rate = get_currency_rate(raw_curr, "EUR")
        price_eur = float(price) * eur_rate
        prev_eur = float(prev_close) * eur_rate if prev_close else price_eur
        quote_source = ticker

        # Optioneel: pak directe Xetra EUR-koers als die binnen realistische bandbreedte (±12%) van US×FX ligt
        if prefer_eur_xetra and raw_curr != "EUR" and ticker in TICKER_TO_EUR_XETRA:
            eu_sym = TICKER_TO_EUR_XETRA[ticker]
            eu_p, eu_prev = _try_fetch_xetra_eur_quote(eu_sym)
            if eu_p and price_eur > 0 and (0.88 <= (eu_p / price_eur) <= 1.12):
                price_eur = eu_p
                prev_eur = eu_prev if eu_prev else eu_p
                quote_source = eu_sym

        day_pct = ((price_eur - prev_eur) / prev_eur * 100.0) if (prev_eur and prev_eur > 0) else 0.0

        known = KNOWN_TICKER_META.get(ticker, {})
        is_etf = ("ETF" in str(info.get("quoteType", "")).upper()) or (known.get("type") == "ETF")
        sec, cnt = resolve_sector_country(ticker, info, is_etf=is_etf)

        div_months, div_cagr = [], 0.0
        try:
            divs = tk.dividends
            if (divs is None or divs.empty) and us_eq and us_eq != ticker:
                divs = yf.Ticker(us_eq).dividends
            if divs is not None and not divs.empty:
                if divs.index.tz is not None:
                    divs = divs.copy()
                    divs.index = divs.index.tz_localize(None)
                div_cagr = _calc_div_cagr(divs)
                recent = divs[divs.index > datetime.now() - timedelta(days=365)]
                for dt_i, amt in recent.items():
                    div_months.append({"month": int(dt_i.month), "amount_native": float(amt)})
        except Exception:
            pass

        next_earnings = None
        if not is_etf:
            try:
                cal = tk.calendar
                if isinstance(cal, dict) and cal.get("Earnings Date"):
                    ed = cal["Earnings Date"][0] if isinstance(cal["Earnings Date"], list) else cal["Earnings Date"]
                    next_earnings = str(ed)[:10]
            except Exception:
                pass

        raw_yield = info.get("trailingAnnualDividendYield") or info.get("dividendYield")
        if raw_yield is not None:
            raw_yield = float(raw_yield)
            if raw_yield > 0.35:
                raw_yield /= 100.0

        beta_val = info.get("beta") or info.get("beta3Year")
        if beta_val is None and is_etf:
            beta_val = 1.0

        return {
            "ticker": ticker,
            "quote_source": quote_source,
            "name": info.get("shortName") or info.get("longName") or known.get("name") or ticker,
            "long_name": info.get("longName") or info.get("shortName") or known.get("name") or ticker,
            "type": "ETF" if is_etf else "Aandeel",
            "sector": sec,
            "country": cnt,
            "currency": raw_curr,
            "eur_rate": eur_rate,
            "live_price": float(price),
            "live_price_eur": price_eur,
            "prev_close_eur": prev_eur,
            "day_change_pct": round(day_pct, 2),
            "target_price": info.get("targetMeanPrice"),
            "beta": float(beta_val) if beta_val is not None else None,
            "div_months": div_months,
            "div_cagr": round(div_cagr, 2),
            "fallback_div_rate": info.get("trailingAnnualDividendRate") or info.get("dividendRate"),
            "fallback_div_yield": raw_yield,
            "next_earnings": next_earnings,
        }
    except Exception:
        return None


@st.cache_data(ttl=900, show_spinner=False)
def fetch_batch_quotes(tickers_tuple: tuple[str, ...], prefer_eur_xetra: bool = True) -> dict[str, dict | None]:
    results: dict[str, dict | None] = {}
    unique = tuple(dict.fromkeys(tickers_tuple))
    if not unique:
        return results
    with ThreadPoolExecutor(max_workers=min(8, len(unique))) as ex:
        futs = {ex.submit(_fetch_single_quote, t, prefer_eur_xetra): t for t in unique}
        for f in as_completed(futs):
            t = futs[f]
            try:
                results[t] = f.result()
            except Exception:
                results[t] = None
    return results


# =====================================================================
# 3. 4-LAAGS FUNDAMENTALS ENGINE (YAHOO -> US ADR -> JAARREKENING -> FINVIZ)
# =====================================================================
@st.cache_data(ttl=1800, show_spinner=False)
def fetch_finviz_data(ticker: str) -> dict:
    clean_t = resolve_us_equivalent(ticker)
    if not clean_t:
        return {}
    out = {}
    try:
        r = requests.get(FINVIZ_URL, params={"t": clean_t}, headers=HEADERS, timeout=6)
        if r.status_code != 200:
            return out

        def _parse(label: str):
            pat = rf">{re.escape(label)}</td>\s*<td[^>]*>.*?<b>\s*([-+]?\d*\.?\d+)%?\s*</b>"
            m = re.search(pat, r.text, re.DOTALL | re.IGNORECASE)
            if m and m.group(1) not in ("-", ""):
                try:
                    return float(m.group(1))
                except Exception:
                    return None
            return None

        out["pe"] = _parse("P/E")
        out["forward_pe"] = _parse("Forward P/E")
        out["peg"] = _parse("PEG")
        out["p_fcf"] = _parse("P/FCF")
        out["roe"] = _parse("ROE")
        out["roic"] = _parse("ROI")
        out["margin"] = _parse("Profit Margin")
        out["de"] = _parse("Debt/Eq")
        out["cr"] = _parse("Current Ratio")
        out["div"] = _parse("Dividend %")
        out["target"] = _parse("Target Price")
        out["eps"] = _parse("EPS (ttm)")
        out["eps_next_5y"] = _parse("EPS next 5Y")
        out["beta"] = _parse("Beta")
    except Exception:
        pass
    return out


def _stmt_series(df: pd.DataFrame | None, candidates: list[str]) -> list[float]:
    if df is None or df.empty:
        return []
    for c in candidates:
        if c in df.index:
            s = df.loc[c].dropna()
            if not s.empty:
                return [float(x) for x in s.values]
    return []


def _cagr_from_stmt(vals_desc: list[float]) -> float | None:
    if len(vals_desc) < 2:
        return None
    latest = vals_desc[0]
    idx_old = min(3, len(vals_desc) - 1)
    oldest = vals_desc[idx_old]
    if latest > 0 and oldest > 0 and idx_old > 0:
        return round((((latest / oldest) ** (1.0 / idx_old)) - 1.0) * 100.0, 2)
    return None


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_fundamentals(ticker: str) -> dict:
    tk = yf.Ticker(ticker)
    us_eq = resolve_us_equivalent(ticker)
    info = {}
    try:
        info = tk.info or {}
    except Exception:
        info = {}

    curr = info.get("currency") or infer_currency_from_ticker(ticker)
    price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("regularMarketPreviousClose")
    if not price:
        try:
            h = tk.history(period="1y")
            if h is not None and not h.empty:
                price = float(h["Close"].iloc[-1])
                info.setdefault("fiftyTwoWeekLow", float(h["Low"].min()))
                info.setdefault("fiftyTwoWeekHigh", float(h["High"].max()))
        except Exception:
            pass

    if curr in ("GBp", "GBX") and price:
        price = float(price) / 100.0
        curr = "GBP"
    info["currency"] = curr
    info["currentPrice"] = float(price) if price else 0.0

    us_tk = yf.Ticker(us_eq) if (us_eq and us_eq != ticker) else None
    if us_tk is not None:
        try:
            us_info = us_tk.info or {}
            us_p = us_info.get("currentPrice") or us_info.get("regularMarketPrice")
            scale = (float(price) / float(us_p)) if (price and us_p and float(us_p) > 0) else get_currency_rate(us_info.get("currency", "USD"), curr)
            ratio_keys = (
                "sector", "country", "trailingPE", "forwardPE", "pegRatio", "returnOnEquity",
                "profitMargins", "debtToEquity", "currentRatio", "dividendYield", "beta",
                "revenueGrowth", "earningsGrowth", "freeCashflow", "marketCap", "totalDebt",
                "totalCash", "ebitda", "sharesOutstanding",
            )
            for k in ratio_keys:
                if info.get(k) is None and us_info.get(k) is not None:
                    info[k] = us_info[k]
            for pk in ("trailingEps", "forwardEps", "targetMeanPrice"):
                if info.get(pk) is None and us_info.get(pk) is not None:
                    info[pk] = float(us_info[pk]) * scale
        except Exception:
            pass

    stmt_src_tk = tk
    inc = bal = cf = None
    try:
        inc, bal, cf = tk.income_stmt, tk.balance_sheet, tk.cashflow
        if (inc is None or inc.empty) and us_tk is not None:
            inc, bal, cf = us_tk.income_stmt, us_tk.balance_sheet, us_tk.cashflow
            stmt_src_tk = us_tk
    except Exception:
        pass

    rev_list = _stmt_series(inc, ["Total Revenue", "Operating Revenue", "TotalRevenue"])
    net_inc_list = _stmt_series(inc, ["Net Income", "Net Income Common Stockholders", "NetIncome"])
    ebit_list = _stmt_series(inc, ["EBIT", "Operating Income", "Total Operating Income As Reported"])
    ebitda_list = _stmt_series(inc, ["EBITDA", "Normalized EBITDA"])
    int_exp_list = _stmt_series(inc, ["Interest Expense", "Interest Expense Non Operating"])
    tax_list = _stmt_series(inc, ["Tax Provision"])
    pretax_list = _stmt_series(inc, ["Pretax Income"])

    equity_list = _stmt_series(bal, ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"])
    debt_list = _stmt_series(bal, ["Total Debt", "Long Term Debt And Capital Lease Obligation", "Long Term Debt"])
    cash_list = _stmt_series(bal, ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"])
    ca_list = _stmt_series(bal, ["Current Assets", "Total Current Assets"])
    cl_list = _stmt_series(bal, ["Current Liabilities", "Total Current Liabilities"])

    fcf_list = _stmt_series(cf, ["Free Cash Flow"])
    if not fcf_list:
        ocf = _stmt_series(cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"])
        capex = _stmt_series(cf, ["Capital Expenditure", "Purchase Of PPE"])
        if ocf and capex:
            fcf_list = [ocf[i] - abs(capex[i]) for i in range(min(len(ocf), len(capex)))]

    fv = fetch_finviz_data(ticker)

    rev_0 = rev_list[0] if rev_list else None
    net_0 = net_inc_list[0] if net_inc_list else None
    ebit_0 = ebit_list[0] if ebit_list else None
    ebitda_0 = ebitda_list[0] if ebitda_list else info.get("ebitda")
    debt_0 = debt_list[0] if debt_list else info.get("totalDebt")
    cash_0 = cash_list[0] if cash_list else info.get("totalCash")
    eq_0 = equity_list[0] if equity_list else None
    fcf_0 = fcf_list[0] if fcf_list else info.get("freeCashflow")
    mcap = info.get("marketCap")

    if stmt_src_tk is us_tk and us_tk is not None:
        try:
            us_mcap = (us_tk.info or {}).get("marketCap")
            if us_mcap:
                mcap = us_mcap
        except Exception:
            pass

    roic_val, roic_src = None, "N/A"
    if ebit_0 is not None and eq_0 is not None:
        eff_tax = 0.21
        if tax_list and pretax_list and pretax_list[0] > 0:
            eff_tax = max(0.05, min(0.35, tax_list[0] / pretax_list[0]))
        nopat = ebit_0 * (1.0 - eff_tax)
        inv_cap = eq_0 + (debt_0 or 0.0) - (cash_0 or 0.0)
        if inv_cap > 0:
            roic_val, roic_src = round((nopat / inv_cap) * 100.0, 1), "Jaarrekening"
    if roic_val is None and fv.get("roic") is not None:
        roic_val, roic_src = round(float(fv["roic"]), 1), "Finviz"

    fcf_margin_val, fcf_margin_src = None, "N/A"
    if fcf_0 is not None and rev_0 and rev_0 > 0:
        fcf_margin_val, fcf_margin_src = round((fcf_0 / rev_0) * 100.0, 1), "Jaarrekening"

    fcf_yield_val, fcf_yield_src = None, "N/A"
    if fcf_0 is not None and mcap and float(mcap) > 0:
        fcf_yield_val, fcf_yield_src = round((float(fcf_0) / float(mcap)) * 100.0, 2), "Jaarrekening"
    elif fv.get("p_fcf") and float(fv["p_fcf"]) > 0:
        fcf_yield_val, fcf_yield_src = round(100.0 / float(fv["p_fcf"]), 2), "Finviz"

    nd_ebitda_val, nd_ebitda_src = None, "N/A"
    if debt_0 is not None and cash_0 is not None and ebitda_0 and float(ebitda_0) > 0:
        nd_ebitda_val, nd_ebitda_src = round((float(debt_0) - float(cash_0)) / float(ebitda_0), 2), "Jaarrekening"

    int_cov_val, int_cov_src = None, "N/A"
    if ebit_0 is not None and int_exp_list and abs(int_exp_list[0]) > 0:
        int_cov_val, int_cov_src = round(ebit_0 / abs(int_exp_list[0]), 1), "Jaarrekening"

    def _pick(yf_val, stmt_val, fv_val, pct=False, scale_de=False):
        if yf_val is not None:
            v = float(yf_val)
            if scale_de and v > 5.0:
                v /= 100.0
            if pct and abs(v) <= 1.0 and v != 0:
                v *= 100.0
            return round(v, 2), "Yahoo"
        if stmt_val is not None:
            return round(float(stmt_val), 2), "Jaarrekening"
        if fv_val is not None:
            return round(float(fv_val), 2), "Finviz"
        return None, "N/A"

    pe_v, pe_s = _pick(info.get("trailingPE"), None, fv.get("pe"))
    fpe_v, fpe_s = _pick(info.get("forwardPE"), None, fv.get("forward_pe"))
    roe_stmt = (net_0 / eq_0 * 100.0) if (net_0 is not None and eq_0 and eq_0 > 0) else None
    roe_v, roe_s = _pick(info.get("returnOnEquity"), roe_stmt, fv.get("roe"), pct=True)
    margin_stmt = (net_0 / rev_0 * 100.0) if (net_0 is not None and rev_0 and rev_0 > 0) else None
    margin_v, margin_s = _pick(info.get("profitMargins"), margin_stmt, fv.get("margin"), pct=True)
    de_stmt = (debt_0 / eq_0) if (debt_0 is not None and eq_0 and eq_0 > 0) else None
    de_v, de_s = _pick(info.get("debtToEquity"), de_stmt, fv.get("de"), scale_de=True)
    cr_stmt = (ca_list[0] / cl_list[0]) if (ca_list and cl_list and cl_list[0] > 0) else None
    cr_v, cr_s = _pick(info.get("currentRatio"), cr_stmt, fv.get("cr"))

    div_raw = info.get("trailingAnnualDividendYield") or info.get("dividendYield")
    if div_raw is not None and float(div_raw) > 0.35:
        div_raw = float(div_raw) / 100.0
    div_v, div_s = _pick(div_raw, None, fv.get("div"), pct=True)

    rev_cagr = _cagr_from_stmt(rev_list)
    if rev_cagr is None and info.get("revenueGrowth") is not None:
        rev_cagr = round(float(info["revenueGrowth"]) * 100.0, 1)
    fcf_cagr = _cagr_from_stmt(fcf_list)

    target_val = info.get("targetMeanPrice")
    if target_val is None and fv.get("target") is not None:
        fv_t = float(fv["target"])
        target_val = fv_t if curr == "USD" else fv_t * get_currency_rate("USD", curr)

    is_etf = "ETF" in str(info.get("quoteType", "")).upper() or KNOWN_TICKER_META.get(ticker, {}).get("type") == "ETF"
    sec, cnt = resolve_sector_country(ticker, info, is_etf=is_etf)
    info["sector"], info["country"] = sec, cnt

    return {
        "info": info,
        "market_cap": float(mcap) if mcap else None,
        "fcf_latest": float(fcf_0) if fcf_0 is not None else None,
        "rev_cagr_3y": rev_cagr,
        "fcf_cagr_3y": fcf_cagr,
        "target_val": float(target_val) if target_val else None,
        "eps_next_5y": fv.get("eps_next_5y"),
        "metrics": {
            "roic": (roic_val, roic_src),
            "fcf_margin": (fcf_margin_val, fcf_margin_src),
            "fcf_yield": (fcf_yield_val, fcf_yield_src),
            "net_debt_ebitda": (nd_ebitda_val, nd_ebitda_src),
            "interest_coverage": (int_cov_val, int_cov_src),
            "pe": (pe_v, pe_s),
            "forward_pe": (fpe_v, fpe_s),
            "roe": (roe_v, roe_s),
            "margin": (margin_v, margin_s),
            "de": (de_v, de_s),
            "cr": (cr_v, cr_s),
            "div": (div_v, div_s),
        },
    }


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_earnings_history(ticker: str) -> list[dict]:
    for cand in [t for t in (ticker, resolve_us_equivalent(ticker)) if t]:
        try:
            tk = yf.Ticker(cand)
            df = tk.get_earnings_dates(limit=12)
            if df is None or df.empty:
                continue
            df = df.copy()
            if getattr(df.index, "tz", None) is not None:
                df.index = df.index.tz_localize(None)
            rep_c = next((c for c in df.columns if "reported" in c.lower()), None)
            est_c = next((c for c in df.columns if "estimate" in c.lower()), None)
            surp_c = next((c for c in df.columns if "surprise" in c.lower()), None)
            if rep_c and est_c:
                past = df[df.index <= datetime.now()].dropna(subset=[rep_c, est_c]).sort_index(ascending=False).head(4)
                out = []
                for idx, row in past.iterrows():
                    est, rep = float(row[est_c]), float(row[rep_c])
                    surp = float(row[surp_c]) if (surp_c and not pd.isna(row[surp_c])) else (((rep - est) / abs(est) * 100.0) if est != 0 else 0.0)
                    out.append({
                        "date": idx.strftime("%Y-%m-%d"),
                        "quarter_label": f"Q{((idx.month - 1) // 3) + 1} '{idx.strftime('%y')}",
                        "reported": rep,
                        "estimate": est,
                        "surprise": round(surp, 2),
                    })
                if out:
                    out.reverse()
                    return out
        except Exception:
            continue
    return []


@st.cache_data(ttl=1800, show_spinner=False)
def search_yahoo_tickers(query: str) -> list[str]:
    try:
        r = requests.get(
            YAHOO_SEARCH_URL,
            params={"q": query, "lang": "en-US", "quotesCount": 15},
            headers=HEADERS,
            timeout=5,
        )
        return [
            f"{q.get('symbol')} | {q.get('shortname') or q.get('longname') or q.get('symbol')}"
            for q in (r.json() or {}).get("quotes", [])
            if q.get("symbol")
        ]
    except Exception:
        return []
