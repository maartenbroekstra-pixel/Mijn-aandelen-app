import pandas as pd
from datetime import date


# =====================================================================
# 1. OFFICIËLE BOX 3 PARAMETERS (BELASTINGDIENST 2025 DEFINITIEF / 2026)
# =====================================================================
BOX3_PARAMS = {
    2025: {
        "vrijstelling_pp": 57684.0,
        "schuldendrempel_pp": 3800.0,
        "forf_sparen": 0.0137,       # Definitief 2025
        "forf_beleggen": 0.0588,     # Definitief 2025
        "forf_schuld": 0.0270,       # Definitief 2025
        "tarief": 0.36,
        "status_note": "Definitieve percentages 2025 (sparen 1,37% | beleggen 5,88% | schulden 2,70%)",
    },
    2026: {
        "vrijstelling_pp": 59357.0,
        "schuldendrempel_pp": 3800.0,
        "forf_sparen": 0.0128,       # Voorlopig 2026 (definitief begin 2027)
        "forf_beleggen": 0.0600,     # Definitief 2026
        "forf_schuld": 0.0270,       # Voorlopig 2026 (definitief begin 2027)
        "tarief": 0.36,
        "status_note": "Officiële percentages 2026 (sparen 1,28% voorlopig | beleggen 6,00% definitief | schulden 2,70% voorlopig)",
    },
}


def extract_year_ledger_summary(transactions: list[dict], year: int) -> dict:
    """
    Haalt netto stortingen (inclusief orderkosten) én bruto/netto dividend voor een specifiek
    belastingjaar rechtstreeks uit het transactie-grootboek.
    Let op: voor de Box 3 Tegenbewijsregeling telt BRUTO dividend (ingehouden bronbelasting
    wordt apart verrekend via voorkoming dubbele belasting).
    """
    buys = sells = divs_gross = divs_tax = 0.0
    for tx in transactions:
        dt = tx["date"]
        if dt.year != year:
            continue
        tt = tx["tx_type"]
        amt = abs(float(tx.get("amount_eur", 0.0)))
        fee = abs(float(tx.get("fee_eur", 0.0)))
        tax = abs(float(tx.get("tax_eur", 0.0)))
        if tt == "BUY":
            buys += amt + fee
        elif tt == "SELL":
            sells += max(0.0, amt - fee)
        elif tt == "DIVIDEND":
            divs_gross += amt
            divs_tax += tax
    return {
        "buys_eur": round(buys, 2),
        "sells_eur": round(sells, 2),
        "net_deposits_eur": round(buys - sells, 2),
        "dividends_gross_eur": round(divs_gross, 2),
        "dividends_tax_eur": round(divs_tax, 2),
        "dividends_net_eur": round(max(0.0, divs_gross - divs_tax), 2),
        "dividends_eur": round(divs_gross, 2),
    }


def _split_adjust_txs_for_valuation(transactions: list[dict]) -> list[dict]:
    """Past pre-split aantallen aan op split-adjusted Yahoo slotkoersen (bijv. 15:1 reverse split)."""
    by_ticker: dict[str, list[dict]] = {}
    for tx in transactions:
        if tx["tx_type"] == "MIGRATION":
            continue
        by_ticker.setdefault(tx["ticker"], []).append(dict(tx))

    adjusted: list[dict] = []
    for _, txs in by_ticker.items():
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
        for d in sorted({tx["date"] for tx in txs}):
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
    return adjusted


def estimate_portfolio_value_on_date(
    transactions: list[dict],
    target_date: date,
    hist_eur_df: pd.DataFrame | None = None,
) -> tuple[float, int, str]:
    """
    Berekent de werkelijke beleggingswaarde op een historische peildatum (bijv. 31-12-2025 voor
    1 januari 2026) op basis van de exacte posities op die datum × historische EUR-slotkoersen
    (met automatische fallback naar de laatste bekende Trade Republic transactieprijs <= peildatum).
    """
    if not transactions:
        return 0.0, 0, "Geen transacties"

    adj_txs = _split_adjust_txs_for_valuation(transactions)
    holdings: dict[str, float] = {}
    last_tr_price: dict[str, float] = {}

    for tx in sorted(adj_txs, key=lambda x: (x["date"], x.get("id", 0))):
        if tx["date"] > target_date:
            continue
        t = tx["ticker"]
        tt = tx["tx_type"]
        sh = float(tx.get("shares", 0.0))
        p_eur = float(tx.get("price_eur", 0.0))
        if tt == "BUY":
            holdings[t] = holdings.get(t, 0.0) + abs(sh)
            if p_eur > 0:
                last_tr_price[t] = p_eur
        elif tt == "SELL":
            holdings[t] = max(0.0, holdings.get(t, 0.0) - abs(sh))
            if p_eur > 0:
                last_tr_price[t] = p_eur

    active = {t: q for t, q in holdings.items() if q > 1e-4}
    if not active:
        return 0.0, 0, "Geen posities op peildatum"

    total_val = 0.0
    used_hist = 0
    used_tr = 0
    ts_target = pd.Timestamp(target_date)

    for t, qty in active.items():
        price_found = None
        if hist_eur_df is not None and not hist_eur_df.empty and t in hist_eur_df.columns:
            sub = hist_eur_df[t].loc[:ts_target].dropna()
            if not sub.empty:
                price_found = float(sub.iloc[-1])
                used_hist += 1
        if price_found is None and t in last_tr_price:
            price_found = float(last_tr_price[t])
            used_tr += 1
        if price_found is not None:
            total_val += qty * price_found

    if used_hist > 0 and used_tr == 0:
        src = f"Historische EUR-slotkoersen ({target_date.strftime('%d-%m-%Y')})"
    elif used_hist > 0:
        src = f"Hist. EUR-slotkoersen ({used_hist}x) + TR-koers fallback ({used_tr}x)"
    else:
        src = f"Laatste TR-transactiekoersen t/m {target_date.strftime('%d-%m-%Y')}"

    return round(total_val, 2), len(active), src


def calculate_box3_comparison(
    year: int,
    has_partner: bool,
    beleggingen_jan1: float,
    spaargeld_jan1: float,
    schulden_jan1: float,
    beleggingen_dec31: float,
    netto_stortingen: float,
    ontvangen_dividend: float,
    ontvangen_rente: float,
    betaalde_schuldrente: float = 0.0,
) -> dict:
    """
    Exacte vergelijking tussen Forfaitaire Overbruggingswet en Tegenbewijsregeling (Werkelijk Rendement):
      1. Officiële Belastingdienst-forfaits (2025 definitief / 2026).
      2. Werkelijk rendement = (Eindwaarde − Beginwaarde − Netto stortingen) + Bruto Dividend + Rente − Schuldrente.
      3. Tegenbewijs kent GEEN heffingsvrij vermogen (36% vanaf € 1 werkelijk rendement).
      4. Inclusief sanity-checks tegen typfouten.
    """
    p = BOX3_PARAMS.get(year, BOX3_PARAMS[2026])
    mult = 2 if has_partner else 1
    vrijstelling_tot = p["vrijstelling_pp"] * mult
    schuldendrempel_tot = p["schuldendrempel_pp"] * mult
    tarief = p["tarief"]

    # 1. Forfaitair stelsel
    aftrekbare_schuld = max(0.0, schulden_jan1 - schuldendrempel_tot)
    bezittingen_tot = spaargeld_jan1 + beleggingen_jan1
    rendementsgrondslag = max(0.0, bezittingen_tot - aftrekbare_schuld)
    grondslag = max(0.0, rendementsgrondslag - vrijstelling_tot)
    aandeel = (grondslag / rendementsgrondslag) if rendementsgrondslag > 0 else 0.0

    forf_spaar_eur = spaargeld_jan1 * p["forf_sparen"]
    forf_bel_eur = beleggingen_jan1 * p["forf_beleggen"]
    forf_schuld_eur = aftrekbare_schuld * p["forf_schuld"]
    forfaitair_rendement = max(0.0, forf_spaar_eur + forf_bel_eur - forf_schuld_eur)
    belastbaar_forfaitair = forfaitair_rendement * aandeel
    tax_forfaitair = belastbaar_forfaitair * tarief

    # 2. Tegenbewijsregeling (Werkelijk Rendement — geen heffingsvrij vermogen)
    koerswinst_beleggingen = (beleggingen_dec31 - beleggingen_jan1) - netto_stortingen
    werkelijk_rendement = koerswinst_beleggingen + ontvangen_dividend + ontvangen_rente - betaalde_schuldrente
    tax_werkelijk = max(0.0, werkelijk_rendement) * tarief

    optimal_tax = min(tax_forfaitair, tax_werkelijk)
    best_regime = "Tegenbewijs (Werkelijk)" if tax_werkelijk < tax_forfaitair else "Forfaitair Stelsel"

    avg_bel = max(1.0, beleggingen_jan1 + (0.5 * netto_stortingen))
    bel_real_pct = ((koerswinst_beleggingen + ontvangen_dividend) / avg_bel * 100.0) if (beleggingen_jan1 > 0 or beleggingen_dec31 > 0) else 0.0
    spaar_real_pct = (ontvangen_rente / spaargeld_jan1 * 100.0) if spaargeld_jan1 > 0 else 0.0
    tot_forf_pct = (forfaitair_rendement / rendementsgrondslag * 100.0) if rendementsgrondslag > 0 else 0.0
    tot_werk_pct = (werkelijk_rendement / max(1.0, rendementsgrondslag + (0.5 * netto_stortingen)) * 100.0) if rendementsgrondslag > 0 else 0.0

    warnings = []
    if beleggingen_jan1 > 5000 and abs(koerswinst_beleggingen) < 5.0:
        warnings.append(
            "Koerswinst komt uit op bijna € 0. Controleer of 'Beleggingen 1 januari' overeenkomt met je echte jaaropgave van 1 januari."
        )
    if spaargeld_jan1 >= 100000 and spaar_real_pct < 0.5:
        warnings.append(
            f"Je ingevulde spaarrente (€ {ontvangen_rente:,.0f}) is slechts {spaar_real_pct:.2f}% van € {spaargeld_jan1:,.0f} spaargeld — controleer of je spaarsaldo of rente geen typfout bevat."
        )

    return {
        "status_note": p["status_note"],
        "forf_sparen_pct": round(p["forf_sparen"] * 100.0, 2),
        "forf_beleggen_pct": round(p["forf_beleggen"] * 100.0, 2),
        "vrijstelling_tot": round(vrijstelling_tot, 2),
        "bezittingen_tot": round(bezittingen_tot, 2),
        "grondslag": round(grondslag, 2),
        "forfaitair_rendement": round(forfaitair_rendement, 2),
        "belastbaar_forfaitair": round(belastbaar_forfaitair, 2),
        "tax_forfaitair": round(tax_forfaitair, 2),
        "koerswinst_beleggingen": round(koerswinst_beleggingen, 2),
        "werkelijk_rendement": round(werkelijk_rendement, 2),
        "tax_werkelijk": round(tax_werkelijk, 2),
        "optimal_tax": round(optimal_tax, 2),
        "besparing": round(abs(tax_forfaitair - tax_werkelijk), 2),
        "best_regime": best_regime,
        "bel_real_pct": round(bel_real_pct, 2),
        "spaar_real_pct": round(spaar_real_pct, 2),
        "tot_forf_pct": round(tot_forf_pct, 2),
        "tot_werk_pct": round(tot_werk_pct, 2),
        "warnings": warnings,
    }


def simulate_fire_with_tax_drag(
    start_capital: float,
    monthly_deposit: float,
    current_age: int,
    years: int,
    expected_return_pct: float,
    has_partner: bool = True,
    switch_to_2029_regime: bool = True,
    tax_rate: float = 0.36,
    heffingsvrij_resultaat_pp: float = 1800.0,
) -> pd.DataFrame:
    """
    Vergelijkt vermogensopbouw onder 3 scenario's:
      1. Bruto (geen Box 3)
      2. Huidig Forfaitair Stelsel (6,00% forfait beleggingen)
      3. Realistisch NL Pad (Forfaitair t/m 2028, vanaf 2029 Vermogensaanwasbelasting 36%)
    """
    start_year = date.today().year
    mult = 2 if has_partner else 1
    hvv_forf = 59357.0 * mult
    hvr_2029 = heffingsvrij_resultaat_pp * mult
    r_ann = expected_return_pct / 100.0
    annual_add = monthly_deposit * 12.0

    v_inleg = start_capital
    v_bruto = start_capital
    v_forf = start_capital
    v_2029 = start_capital
    cum_tax_2029 = 0.0

    rows = []
    for y in range(1, years + 1):
        cal_year = start_year + y
        age = current_age + y

        v_inleg += annual_add
        v_bruto = (v_bruto + annual_add * 0.5) * (1.0 + r_ann) + annual_add * 0.5

        jan1_forf = v_forf
        grondslag_f = max(0.0, jan1_forf - hvv_forf)
        aandeel_f = (grondslag_f / jan1_forf) if jan1_forf > 0 else 0.0
        tax_f = (jan1_forf * 0.0600 * aandeel_f) * tax_rate
        v_forf = (v_forf + annual_add * 0.5) * (1.0 + r_ann) + annual_add * 0.5 - tax_f

        jan1_29 = v_2029
        gain_29 = (jan1_29 + annual_add * 0.5) * r_ann
        if switch_to_2029_regime and cal_year >= 2029:
            tax_29 = max(0.0, gain_29 - hvr_2029) * tax_rate
        else:
            grondslag_29 = max(0.0, jan1_29 - hvv_forf)
            aandeel_29 = (grondslag_29 / jan1_29) if jan1_29 > 0 else 0.0
            tax_29 = (jan1_29 * 0.0600 * aandeel_29) * tax_rate
        v_2029 = jan1_29 + annual_add + gain_29 - tax_29
        cum_tax_2029 += tax_29

        rows.append({
            "Jaar": cal_year,
            "Leeftijd": age,
            "Eigen Inleg (€)": round(v_inleg, 0),
            "Bruto (Zonder Box 3)": round(v_bruto, 0),
            "Forfaitair Stelsel": round(v_forf, 0),
            "NL Pad (2029+ Aanwas)": round(v_2029, 0),
            "Cumulatieve Box 3 (€)": round(cum_tax_2029, 0),
        })

    return pd.DataFrame(rows)
