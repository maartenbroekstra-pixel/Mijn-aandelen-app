import re
import requests
import numpy as np
import pandas as pd
import yfinance as yf
import streamlit as st
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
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

CET_TZ = ZoneInfo("Europe/Amsterdam")

_COUNTRY_FIN_CURRENCY = {
    "Netherlands": "EUR",
    "Germany": "EUR",
    "France": "EUR",
    "Spain": "EUR",
    "Italy": "EUR",
    "Belgium": "EUR",
    "Finland": "EUR",
    "Ireland": "EUR",
    "Denmark": "DKK",
    "Switzerland": "CHF",
    "United Kingdom": "GBP",
    "China": "CNY",
    "South Korea": "KRW",
    "Japan": "JPY",
    "United States": "USD",
    "Singapore": "USD",
    "Chile": "USD",
}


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


def _infer_statement_currency(ticker: str, info: dict, fallback_curr: str) -> str:
    fc = info.get("financialCurrency")
    if fc:
        return str(fc).strip().upper()
    cnt = info.get("country") or KNOWN_TICKER_META.get(ticker, {}).get("country")
    if cnt in _COUNTRY_FIN_CURRENCY:
        return _COUNTRY_FIN_CURRENCY[cnt]
    return fallback_curr


def _format_market_ts(ts_val) -> tuple[float, str]:
    if not ts_val:
        return 0.0, "Onbekend"
    try:
        if isinstance(ts_val, (int, float)) and ts_val > 1e8:
            dt_cet = datetime.fromtimestamp(float(ts_val), tz=CET_TZ)
        elif hasattr(ts_val, "to_pydatetime"):
            dt_raw = ts_val.to_pydatetime()
            dt_cet = dt_raw.astimezone(CET_TZ) if dt_raw.tzinfo else dt_raw.replace(tzinfo=CET_TZ)
        else:
            return 0.0, "Onbekend"
        now_cet = datetime.now(CET_TZ)
        lbl = dt_cet.strftime("%H:%M") if dt_cet.date() == now_cet.date() else dt_cet.strftime("%d-%m %H:%M")
        return dt_cet.timestamp(), lbl
    except Exception:
        return 0.0, "Onbekend"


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

    extra_rates = {**FALLBACK_EUR_RATES, "KRW": 0.00067, "TWD": 0.029}
    return (extra_rates.get(fc_up, 1.0) / extra_rates.get(tc_up, 1.0)) * factor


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
# 2. TIJDSLOT-GESTUURDE LIVE QUOTES (NOOIT MEER BEVROREN 17:30 XETRA)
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


def _try_fetch_xetra_eur_quote(eur_ticker: str) -> tuple[float | None, float | None, float, str]:
    """Haalt directe Europese EUR-koers op inclusief exacte handelstimestamp."""
    try:
        tk_eu = yf.Ticker(eur_ticker)
        p = prev = None
        ts_epoch = 0.0
        ts_lbl = "Onbekend"

        try:
            fi = tk_eu.fast_info
            curr = getattr(fi, "currency", None)
            if curr is None or str(curr).upper() == "EUR":
                p = getattr(fi, "last_price", None)
                prev = getattr(fi, "previous_close", None)
        except Exception:
            pass

        try:
            h_intra = tk_eu.history(period="5d", interval="1h")
            if h_intra is not None and not h_intra.empty:
                ts_epoch, ts_lbl = _format_market_ts(h_intra.index[-1])
                if not p:
                    p = float(h_intra["Close"].dropna().iloc[-1])
        except Exception:
            pass

        if not p:
            h = tk_eu.history(period="5d")
            if h is not None and not h.empty:
                p = float(h["Close"].dropna().iloc[-1])
                prev = float(h["Close"].dropna().iloc[-2]) if len(h) > 1 else p
                if ts_epoch == 0.0:
                    ts_epoch, ts_lbl = _format_market_ts(h.index[-1])

        if p and float(p) > 0:
            return float(p), float(prev) if prev else float(p), ts_epoch, ts_lbl
    except Exception:
        pass
    return None, None, 0.0, "Onbekend"


def _is_us_market_window_cet() -> bool:
    """Wall Street is open van 15:30 tot 22:30 CET (ma-vr); Xetra sluit om 17:30 CET."""
    now_cet = datetime.now(CET_TZ)
    if now_cet.weekday() >= 5:
        return False
    h_dec = now_cet.hour + (now_cet.minute / 60.0)
    return 15.5 <= h_dec <= 22.5


def _is_eu_only_window_cet() -> bool:
    """Europa open terwijl VS nog dicht is: 08:00 tot 15:30 CET (ma-vr)."""
    now_cet = datetime.now(CET_TZ)
    if now_cet.weekday() >= 5:
        return False
    h_dec = now_cet.hour + (now_cet.minute / 60.0)
    return 8.0 <= h_dec < 15.5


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
        primary_ts, primary_ts_lbl = _format_market_ts(info.get("regularMarketTime"))

        if not price or primary_ts == 0.0:
            try:
                h_i = tk.history(period="5d", interval="1h")
                if h_i is not None and not h_i.empty:
                    if not price:
                        price = float(h_i["Close"].dropna().iloc[-1])
                    if primary_ts == 0.0:
                        primary_ts, primary_ts_lbl = _format_market_ts(h_i.index[-1])
            except Exception:
                pass

        if not price:
            h = tk.history(period="5d")
            if h is not None and not h.empty:
                price = float(h["Close"].dropna().iloc[-1])
                prev_close = float(h["Close"].dropna().iloc[-2]) if len(h) > 1 else price
                if primary_ts == 0.0:
                    primary_ts, primary_ts_lbl = _format_market_ts(h.index[-1])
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
        quote_source = f"{ticker} (Live FX)" if raw_curr != "EUR" else ticker
        quote_time_lbl = primary_ts_lbl

        # Tijdslot-gestuurde keuze voor niet-EUR aandelen:
        # - 08:00-15:30 CET: pak Xetra EUR (VS is dicht)
        # - 15:30-22:30 CET: blijf op live US × EUR/USD (Xetra sluit 17:30!)
        # - Buiten beursuren: pak de meest recente timestamp
        if prefer_eur_xetra and raw_curr != "EUR" and ticker in TICKER_TO_EUR_XETRA:
            us_live_now = _is_us_market_window_cet() and raw_curr == "USD"
            if not us_live_now:
                eu_sym = TICKER_TO_EUR_XETRA[ticker]
                eu_p, eu_prev, eu_ts, eu_ts_lbl = _try_fetch_xetra_eur_quote(eu_sym)
                if eu_p and price_eur > 0 and (0.88 <= (eu_p / price_eur) <= 1.12):
                    if _is_eu_only_window_cet() or (eu_ts >= primary_ts - 600):
                        price_eur = eu_p
                        prev_eur = eu_prev if eu_prev else eu_p
                        quote_source = eu_sym
                        quote_time_lbl = eu_ts_lbl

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
            "quote_time": quote_time_lbl,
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
# 3. 5-LAAGS FUNDAMENTALS ENGINE (OOK ALS YAHOO tk.info GEBLOKKEERD IS)
# =====================================================================
def _parse_finviz_money(val_str: str | None) -> float | None:
    if not val_str or val_str.strip() in ("-", ""):
        return None
    s = val_str.strip().upper().replace(",", "")
    mult = 1.0
    if s.endswith("T"):
        mult, s = 1e12, s[:-1]
    elif s.endswith("B"):
        mult, s = 1e9, s[:-1]
    elif s.endswith("M"):
        mult, s = 1e6, s[:-1]
    elif s.endswith("K"):
        mult, s = 1e3, s[:-1]
    try:
        return float(s) * mult
    except Exception:
        return None


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_finviz_data(ticker: str) -> dict:
    clean_t = resolve_us_equivalent(ticker)
    if not clean_t:
        return {}
    out = {}
    try:
        sess = requests.Session()
        headers = {
            **HEADERS,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://finviz.com/",
        }
        r = sess.get(FINVIZ_URL, params={"t": clean_t}, headers=headers, timeout=6)
        if r.status_code != 200:
            return out

        def _parse_raw(label: str) -> str | None:
            pat = rf">{re.escape(label)}</td>\s*<td[^>]*>.*?<b>\s*([^<]+?)\s*</b>"
            m = re.search(pat, r.text, re.DOTALL | re.IGNORECASE)
            if m and m.group(1).strip() not in ("-", ""):
                return m.group(1).strip()
            return None

        def _parse_num(label: str) -> float | None:
            raw = _parse_raw(label)
            if not raw:
                return None
            m = re.search(r"[-+]?\d*\.?\d+", raw.replace(",", ""))
            return float(m.group(0)) if m else None

        out["market_cap_usd"] = _parse_finviz_money(_parse_raw("Market Cap"))
        out["pe"] = _parse_num("P/E")
        out["forward_pe"] = _parse_num("Forward P/E")
        out["peg"] = _parse_num("PEG")
        out["p_fcf"] = _parse_num("P/FCF")
        out["roe"] = _parse_num("ROE")
        out["roic"] = _parse_num("ROI")
        out["margin"] = _parse_num("Profit Margin")
        out["de"] = _parse_num("Debt/Eq")
        out["cr"] = _parse_num("Current Ratio")
        out["div"] = _parse_num("Dividend %")
        out["target"] = _parse_num("Target Price")
        out["eps"] = _parse_num("EPS (ttm)")
        out["eps_next_5y"] = _parse_num("EPS next 5Y")
        out["beta"] = _parse_num("Beta")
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


def _extract_forward_eps_from_estimates(tk_obj) -> float | None:
    """Leest verwachte winst (0y / +1y) uit aparte yfinance earnings_estimate tabel."""
    try:
        ee = getattr(tk_obj, "earnings_estimate", None)
        if ee is not None and not ee.empty:
            avg_col = next((c for c in ee.columns if "avg" in str(c).lower()), None)
            if avg_col:
                for row_k in ("+1y", "0y"):
                    if row_k in ee.index:
                        val = ee.loc[row_k, avg_col]
                        if pd.notna(val) and float(val) > 0:
                            return float(val)
    except Exception:
        pass
    return None


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_fundamentals(ticker: str) -> dict:
    """
    5-laags fundamentals- en Reverse-DCF-engine:
    Yahoo info -> fast_info -> US ADR -> Jaarrekeningen (valuta-uitgelijnd) -> Finviz.
    Werkt ook volledig wanneer Streamlit Cloud geen `tk.info` van Yahoo krijgt.
    """
    tk = yf.Ticker(ticker)
    us_eq = resolve_us_equivalent(ticker)
    us_tk = yf.Ticker(us_eq) if (us_eq and us_eq != ticker) else None

    info = {}
    try:
        info = tk.info or {}
    except Exception:
        info = {}

    fi_mcap = fi_shares = fi_price = fi_curr = None
    try:
        fi = tk.fast_info
        fi_mcap = getattr(fi, "market_cap", None)
        fi_shares = getattr(fi, "shares", None)
        fi_price = getattr(fi, "last_price", None)
        fi_curr = getattr(fi, "currency", None)
    except Exception:
        pass

    curr = info.get("currency") or fi_curr or infer_currency_from_ticker(ticker)
    price = info.get("currentPrice") or info.get("regularMarketPrice") or fi_price or info.get("regularMarketPreviousClose")
    if not price or not info.get("fiftyTwoWeekHigh"):
        try:
            h = tk.history(period="1y")
            if h is not None and not h.empty:
                if not price:
                    price = float(h["Close"].dropna().iloc[-1])
                info.setdefault("fiftyTwoWeekLow", float(h["Low"].min()))
                info.setdefault("fiftyTwoWeekHigh", float(h["High"].max()))
        except Exception:
            pass

    if curr in ("GBp", "GBX") and price:
        price = float(price) / 100.0
        curr = "GBP"
    price = float(price) if price else 0.0
    info["currency"] = curr
    info["currentPrice"] = price

    # US ADR info aanvulling
    if us_tk is not None:
        try:
            us_info = us_tk.info or {}
            us_p = us_info.get("currentPrice") or us_info.get("regularMarketPrice")
            scale = (price / float(us_p)) if (price > 0 and us_p and float(us_p) > 0) else get_currency_rate(us_info.get("currency", "USD"), curr)
            ratio_keys = (
                "sector", "country", "trailingPE", "forwardPE", "pegRatio", "returnOnEquity",
                "profitMargins", "debtToEquity", "currentRatio", "dividendYield", "beta",
                "revenueGrowth", "earningsGrowth", "freeCashflow", "totalDebt",
                "totalCash", "ebitda", "sharesOutstanding", "financialCurrency",
            )
            for k in ratio_keys:
                if info.get(k) is None and us_info.get(k) is not None:
                    info[k] = us_info[k]
            for pk in ("trailingEps", "forwardEps", "targetMeanPrice"):
                if info.get(pk) is None and us_info.get(pk) is not None:
                    info[pk] = float(us_info[pk]) * scale
        except Exception:
            pass

    known = KNOWN_TICKER_META.get(ticker, {}) or (KNOWN_TICKER_META.get(us_eq, {}) if us_eq else {})
    is_etf = "ETF" in str(info.get("quoteType", "")).upper() or known.get("type") == "ETF"
    sec, cnt = resolve_sector_country(ticker, info, is_etf=is_etf)
    info["sector"], info["country"] = sec, cnt
    if not info.get("longName") and known.get("name"):
        info["longName"] = known["name"]

    # Jaarrekeningen (blijven werken zelfs als tk.info leeg is)
    inc = bal = cf = None
    try:
        inc, bal, cf = tk.income_stmt, tk.balance_sheet, tk.cashflow
        if (inc is None or inc.empty) and us_tk is not None:
            inc, bal, cf = us_tk.income_stmt, us_tk.balance_sheet, us_tk.cashflow
    except Exception:
        pass

    rev_list = _stmt_series(inc, ["Total Revenue", "Operating Revenue", "TotalRevenue"])
    net_inc_list = _stmt_series(inc, ["Net Income", "Net Income Common Stockholders", "NetIncome"])
    ebit_list = _stmt_series(inc, ["EBIT", "Operating Income", "Total Operating Income As Reported"])
    ebitda_list = _stmt_series(inc, ["EBITDA", "Normalized EBITDA"])
    int_exp_list = _stmt_series(inc, ["Interest Expense", "Interest Expense Non Operating"])
    tax_list = _stmt_series(inc, ["Tax Provision"])
    pretax_list = _stmt_series(inc, ["Pretax Income"])
    diluted_eps_list = _stmt_series(inc, ["Diluted EPS", "Basic EPS"])
    diluted_sh_list = _stmt_series(inc, ["Diluted Average Shares", "Basic Average Shares"])

    equity_list = _stmt_series(bal, ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"])
    debt_list = _stmt_series(bal, ["Total Debt", "Long Term Debt And Capital Lease Obligation", "Long Term Debt"])
    cash_list = _stmt_series(bal, ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"])
    ca_list = _stmt_series(bal, ["Current Assets", "Total Current Assets"])
    cl_list = _stmt_series(bal, ["Current Liabilities", "Total Current Liabilities"])
    bal_sh_list = _stmt_series(bal, ["Ordinary Shares Number", "Share Issued"])

    fcf_list = _stmt_series(cf, ["Free Cash Flow"])
    if not fcf_list:
        ocf = _stmt_series(cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"])
        capex = _stmt_series(cf, ["Capital Expenditure", "Purchase Of PPE"])
        if ocf and capex:
            fcf_list = [ocf[i] - abs(capex[i]) for i in range(min(len(ocf), len(capex)))]

    fv = fetch_finviz_data(ticker)

    # 5-laags Market Cap reconstructie (altijd in koersvaluta `curr`)
    mcap = None
    mcap_src = "N/A"
    if info.get("marketCap") and float(info["marketCap"]) > 0:
        mcap, mcap_src = float(info["marketCap"]), "Yahoo"
    elif fi_mcap and float(fi_mcap) > 0:
        mcap, mcap_src = float(fi_mcap), "Yahoo FastInfo"
    elif price > 0:
        sh_est = None
        for cand_sh in (
            fi_shares,
            info.get("sharesOutstanding"),
            bal_sh_list[0] if bal_sh_list else None,
            diluted_sh_list[0] if diluted_sh_list else None,
        ):
            if cand_sh and float(cand_sh) > 1e5:
                sh_est = float(cand_sh)
                break
        if sh_est:
            mcap, mcap_src = price * sh_est, "Koers × Aandelen"
    if mcap is None and fv.get("market_cap_usd"):
        mcap = float(fv["market_cap_usd"]) * get_currency_rate("USD", curr)
        mcap_src = "Finviz"

    # Valuta-uitlijning: zet jaarrekening-bedragen (FCF, Net Income) om naar koersvaluta `curr`
    fin_curr = _infer_statement_currency(ticker, info, fallback_curr=curr)
    fin_to_curr = get_currency_rate(fin_curr, curr)

    rev_0 = rev_list[0] if rev_list else None
    net_0 = net_inc_list[0] if net_inc_list else None
    ebit_0 = ebit_list[0] if ebit_list else None
    ebitda_0 = ebitda_list[0] if ebitda_list else info.get("ebitda")
    debt_0 = debt_list[0] if debt_list else info.get("totalDebt")
    cash_0 = cash_list[0] if cash_list else info.get("totalCash")
    eq_0 = equity_list[0] if equity_list else None

    # Slimme FCF-keuze: laatste jaar, of 3-jaars gemiddelde als laatste jaar afwijkend/negatief is
    fcf_raw = fcf_list[0] if fcf_list else info.get("freeCashflow")
    fcf_basis_note = "Laatste boekjaar"
    if (fcf_raw is None or float(fcf_raw) <= 0) and len(fcf_list) >= 2:
        avg_3y = float(np.mean(fcf_list[:3]))
        if avg_3y > 0:
            fcf_raw = avg_3y
            fcf_basis_note = "3-jaars gemiddelde FCF (laatste jaar afwijkend)"

    fcf_aligned = (float(fcf_raw) * fin_to_curr) if fcf_raw is not None else None
    net_aligned = (float(net_0) * fin_to_curr) if net_0 is not None else None

    # ROIC (uit jaarrekening of Finviz)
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

    # FCF Marge & FCF Yield
    fcf_margin_val, fcf_margin_src = None, "N/A"
    if fcf_raw is not None and rev_0 and rev_0 > 0:
        fcf_margin_val, fcf_margin_src = round((float(fcf_raw) / rev_0) * 100.0, 1), "Jaarrekening"

    fcf_yield_val, fcf_yield_src = None, "N/A"
    if fcf_aligned is not None and mcap and mcap > 0:
        fcf_yield_val, fcf_yield_src = round((fcf_aligned / mcap) * 100.0, 2), f"Jaarrekening ({mcap_src})"
    elif fv.get("p_fcf") and float(fv["p_fcf"]) > 0:
        fcf_yield_val, fcf_yield_src = round(100.0 / float(fv["p_fcf"]), 2), "Finviz"

    # Net Debt / EBITDA & Interest Coverage
    nd_ebitda_val, nd_ebitda_src = None, "N/A"
    if debt_0 is not None and cash_0 is not None and ebitda_0 and float(ebitda_0) > 0:
        nd_ebitda_val, nd_ebitda_src = round((float(debt_0) - float(cash_0)) / float(ebitda_0), 2), "Jaarrekening"

    int_cov_val, int_cov_src = None, "N/A"
    if ebit_0 is not None and int_exp_list and abs(int_exp_list[0]) > 0:
        int_cov_val, int_cov_src = round(ebit_0 / abs(int_exp_list[0]), 1), "Jaarrekening"

    # Trailing P/E (Yahoo -> Market Cap / Net Income -> Koers / EPS -> Finviz)
    pe_stmt = None
    if mcap and net_aligned and net_aligned > 0:
        pe_stmt = mcap / net_aligned
    elif price > 0 and diluted_eps_list and diluted_eps_list[0] > 0:
        pe_stmt = price / (diluted_eps_list[0] * fin_to_curr)

    # Forward P/E (Yahoo info -> earnings_estimate tabel -> Finviz)
    fpe_est = None
    if price > 0 and not info.get("forwardPE"):
        own_fwd_eps = _extract_forward_eps_from_estimates(tk)
        us_fwd_eps = _extract_forward_eps_from_estimates(us_tk) if (own_fwd_eps is None and us_tk) else None
        if own_fwd_eps and own_fwd_eps > 0:
            fpe_est = price / (own_fwd_eps * fin_to_curr)
        elif us_fwd_eps and us_fwd_eps > 0:
            fpe_est = price / (us_fwd_eps * get_currency_rate("USD", curr))

    def _pick(yf_val, stmt_val, fv_val, pct=False, scale_de=False, stmt_lbl="Jaarrekening"):
        if yf_val is not None:
            v = float(yf_val)
            if scale_de and v > 5.0:
                v /= 100.0
            if pct and abs(v) <= 1.0 and v != 0:
                v *= 100.0
            return round(v, 2), "Yahoo"
        if stmt_val is not None and 0.0 < abs(float(stmt_val)) < 10000:
            return round(float(stmt_val), 2), stmt_lbl
        if fv_val is not None:
            return round(float(fv_val), 2), "Finviz"
        return None, "N/A"

    pe_v, pe_s = _pick(info.get("trailingPE"), pe_stmt, fv.get("pe"))
    fpe_v, fpe_s = _pick(info.get("forwardPE"), fpe_est, fv.get("forward_pe"), stmt_lbl="Analisten-raming")
    roe_stmt = (net_0 / eq_0 * 100.0) if (net_0 is not None and eq_0 and eq_0 > 0) else None
    roe_v, roe_s = _pick(info.get("returnOnEquity"), roe_stmt, fv.get("roe"), pct=True)
    margin_stmt = (net_0 / rev_0 * 100.0) if (net_0 is not None and rev_0 and rev_0 > 0) else None
    margin_v, margin_s = _pick(info.get("profitMargins"), margin_stmt, fv.get("margin"), pct=True)
    de_stmt = (debt_0 / eq_0) if (debt_0 is not None and eq_0 and eq_0 > 0) else None
    de_v, de_s = _pick(info.get("debtToEquity"), de_stmt, fv.get("de"), scale_de=True)
    cr_stmt = (ca_list[0] / cl_list[0]) if (ca_list and cl_list and cl_list[0] > 0) else None
    cr_v, cr_s = _pick(info.get("currentRatio"), cr_stmt, fv.get("cr"))

    # Dividend Yield ook uit echte dividend-serie indien info geblokkeerd is
    div_stmt = None
    if price > 0 and info.get("dividendYield") is None and info.get("trailingAnnualDividendYield") is None:
        try:
            d_ser = tk.dividends
            if d_ser is not None and not d_ser.empty:
                if d_ser.index.tz is not None:
                    d_ser = d_ser.copy()
                    d_ser.index = d_ser.index.tz_localize(None)
                last_12m = float(d_ser[d_ser.index > datetime.now() - timedelta(days=365)].sum())
                if last_12m > 0:
                    div_stmt = (last_12m / price) * 100.0
        except Exception:
            pass
    div_raw = info.get("trailingAnnualDividendYield") or info.get("dividendYield")
    if div_raw is not None and float(div_raw) > 0.35:
        div_raw = float(div_raw) / 100.0
    div_v, div_s = _pick(div_raw, div_stmt, fv.get("div"), pct=True, stmt_lbl="Dividendhistorie")

    rev_cagr = _cagr_from_stmt(rev_list)
    if rev_cagr is None and info.get("revenueGrowth") is not None:
        rev_cagr = round(float(info["revenueGrowth"]) * 100.0, 1)
    fcf_cagr = _cagr_from_stmt(fcf_list)

    target_val = info.get("targetMeanPrice")
    if target_val is None and fv.get("target") is not None:
        fv_t = float(fv["target"])
        target_val = fv_t if curr == "USD" else fv_t * get_currency_rate("USD", curr)

    return {
        "info": info,
        "market_cap": mcap,
        "market_cap_src": mcap_src,
        "fcf_latest": fcf_aligned,
        "fcf_basis_note": fcf_basis_note,
        "statement_currency": fin_curr,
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
