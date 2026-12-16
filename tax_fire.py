import pandas as pd
from datetime import date


def extract_year_ledger_summary(transactions: list[dict], year: int) -> dict:
    """Haalt netto stortingen en ontvangen dividend voor een specifiek belastingjaar direct uit het grootboek."""
    buys = sells = divs = 0.0
    for tx in transactions:
        dt = tx["date"]
        if dt.year != year:
            continue
        amt = float(tx.get("amount_eur", 0.0))
        if tx["tx_type"] == "BUY":
            buys += amt
        elif tx["tx_type"] == "SELL":
            sells += amt
        elif tx["tx_type"] == "DIVIDEND":
            divs += amt
    return {
        "buys_eur": round(buys, 2),
        "sells_eur": round(sells, 2),
        "net_deposits_eur": round(buys - sells, 2),
        "dividends_eur": round(divs, 2),
    }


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
    Exacte vergelijking tussen Forfaitaire Overbruggingswet en Tegenbewijsregeling (Werkelijk Rendement).
    Fix t.o.v. oude app:
      1. Werkelijk rendement = (Eindwaarde - Beginwaarde - Netto stortingen) + Dividend + Rente - Schuldrente.
      2. Tegenbewijs kent GEEN heffingsvrij vermogen (36% vanaf € 1 werkelijk rendement).
      3. Belastingplichtige betaalt altijd het laagste van beide stelsels.
    """
    mult = 2 if has_partner else 1
    if year == 2025:
        vrijstelling_pp = 57684.0
        forf_sparen, forf_beleggen, forf_schuld = 0.0144, 0.0588, 0.0262
    else:
        # 2026 (voorlopig / begroting)
        vrijstelling_pp = 59357.0
        forf_sparen, forf_beleggen, forf_schuld = 0.0150, 0.0604, 0.0270

    schuldendrempel_tot = 3800.0 * mult
    vrijstelling_tot = vrijstelling_pp * mult
    tarief = 0.36

    # 1. Forfaitair stelsel
    aftrekbare_schuld = max(0.0, schulden_jan1 - schuldendrempel_tot)
    bezittingen_tot = spaargeld_jan1 + beleggingen_jan1
    rendementsgrondslag = max(0.0, bezittingen_tot - aftrekbare_schuld)
    grondslag = max(0.0, rendementsgrondslag - vrijstelling_tot)
    aandeel = (grondslag / rendementsgrondslag) if rendementsgrondslag > 0 else 0.0

    forfaitair_rendement = max(
        0.0,
        (spaargeld_jan1 * forf_sparen) + (beleggingen_jan1 * forf_beleggen) - (aftrekbare_schuld * forf_schuld),
    )
    belastbaar_forfaitair = forfaitair_rendement * aandeel
    tax_forfaitair = belastbaar_forfaitair * tarief

    # 2. Tegenbewijsregeling (Werkelijk Rendement — geen heffingsvrij vermogen!)
    koerswinst_beleggingen = (beleggingen_dec31 - beleggingen_jan1) - netto_stortingen
    werkelijk_rendement = koerswinst_beleggingen + ontvangen_dividend + ontvangen_rente - betaalde_schuldrente
    tax_werkelijk = max(0.0, werkelijk_rendement) * tarief

    optimal_tax = min(tax_forfaitair, tax_werkelijk)
    best_regime = "Tegenbewijs (Werkelijk)" if tax_werkelijk < tax_forfaitair else "Forfaitair Stelsel"

    return {
        "vrijstelling_tot": round(vrijstelling_tot, 2),
        "grondslag": round(grondslag, 2),
        "belastbaar_forfaitair": round(belastbaar_forfaitair, 2),
        "tax_forfaitair": round(tax_forfaitair, 2),
        "koerswinst_beleggingen": round(koerswinst_beleggingen, 2),
        "werkelijk_rendement": round(werkelijk_rendement, 2),
        "tax_werkelijk": round(tax_werkelijk, 2),
        "optimal_tax": round(optimal_tax, 2),
        "besparing": round(abs(tax_forfaitair - tax_werkelijk), 2),
        "best_regime": best_regime,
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
      2. Huidig Forfaitair Stelsel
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

        # 1. Eigen inleg & Bruto
        v_inleg += annual_add
        v_bruto = (v_bruto + annual_add * 0.5) * (1.0 + r_ann) + annual_add * 0.5

        # 2. Huidig Forfaitair Stelsel
        jan1_forf = v_forf
        grondslag_f = max(0.0, jan1_forf - hvv_forf)
        aandeel_f = (grondslag_f / jan1_forf) if jan1_forf > 0 else 0.0
        tax_f = (jan1_forf * 0.0604 * aandeel_f) * tax_rate
        v_forf = (v_forf + annual_add * 0.5) * (1.0 + r_ann) + annual_add * 0.5 - tax_f

        # 3. Realistisch NL Pad (2029+ Vermogensaanwasbelasting)
        jan1_29 = v_2029
        gain_29 = (jan1_29 + annual_add * 0.5) * r_ann
        if switch_to_2029_regime and cal_year >= 2029:
            tax_29 = max(0.0, gain_29 - hvr_2029) * tax_rate
        else:
            grondslag_29 = max(0.0, jan1_29 - hvv_forf)
            aandeel_29 = (grondslag_29 / jan1_29) if jan1_29 > 0 else 0.0
            tax_29 = (jan1_29 * 0.0604 * aandeel_29) * tax_rate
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
