import pandas as pd
from datetime import date


# =====================================================================
# 1. TOEKOMSTBESTENDIGE BOX 3 REGIMES & PARAMETERS (2025 -> 2035+)
# =====================================================================
KNOWN_BOX3_PARAMS = {
    2025: {
        "regime": "overbrugging",
        "vrijstelling_pp": 57684.0,
        "schuldendrempel_pp": 3800.0,
        "forf_sparen": 0.0137,       # Definitief 2025
        "forf_beleggen": 0.0588,     # Definitief 2025
        "forf_schuld": 0.0270,       # Definitief 2025
        "tarief": 0.36,
        "heffingsvrij_resultaat_pp": 0.0,
        "status_note": "Overbruggingswet 2025 — definitieve cijfers (sparen 1,37% | beleggen 5,88% | schulden 2,70%)",
    },
    2026: {
        "regime": "overbrugging",
        "vrijstelling_pp": 59357.0,
        "schuldendrempel_pp": 3800.0,
        "forf_sparen": 0.0128,       # Voorlopig 2026
        "forf_beleggen": 0.0600,     # Definitief 2026
        "forf_schuld": 0.0270,       # Voorlopig 2026
        "tarief": 0.36,
        "heffingsvrij_resultaat_pp": 0.0,
        "status_note": "Overbruggingswet 2026 — officiële cijfers (sparen 1,28% voorlopig | beleggen 6,00% definitief | schulden 2,70%)",
    },
    2027: {
        "regime": "overbrugging",
        "vrijstelling_pp": 60500.0,
        "schuldendrempel_pp": 3900.0,
        "forf_sparen": 0.0130,
        "forf_beleggen": 0.0600,
        "forf_schuld": 0.0270,
        "tarief": 0.36,
        "heffingsvrij_resultaat_pp": 0.0,
        "status_note": "Overbruggingswet 2027 — prognose (pas eenvoudig aan onder Tarieven zodra definitief)",
    },
    2028: {
        "regime": "overbrugging",
        "vrijstelling_pp": 61700.0,
        "schuldendrempel_pp": 4000.0,
        "forf_sparen": 0.0130,
        "forf_beleggen": 0.0600,
        "forf_schuld": 0.0270,
        "tarief": 0.36,
        "heffingsvrij_resultaat_pp": 0.0,
        "status_note": "Overbruggingswet 2028 — laatste overbruggingsjaar vóór 2029+ winstbelasting (prognose, aanpasbaar)",
    },
}


def get_box3_year_defaults(year: int) -> dict:
    """Geeft voor elk belastingjaar (ook 2029, 2030, 2035+) passende standaardparameters terug."""
    if year in KNOWN_BOX3_PARAMS:
        return KNOWN_BOX3_PARAMS[year].copy()
    if year < 2025:
        base = KNOWN_BOX3_PARAMS[2025].copy()
        base["status_note"] = f"Overbruggingswet {year} — controleer/pas percentages aan onder Tarieven"
        return base
    # Vanaf 2029: Vermogenswinstbelasting (besluit Eerste Kamer — realisatiebelasting)
    yrs_since_2029 = max(0, year - 2029)
    hvr_est = round(1800.0 * (1.02 ** yrs_since_2029), 0)
    return {
        "regime": "winstbelasting",
        "vrijstelling_pp": 0.0,
        "schuldendrempel_pp": 0.0,
        "forf_sparen": 0.0,
        "forf_beleggen": 0.0,
        "forf_schuld": 0.0,
        "tarief": 0.36,
        "heffingsvrij_resultaat_pp": hvr_est,
        "status_note": f"Nieuw Box 3 stelsel {year} — Vermogenswinstbelasting (belasting op direct rendement + gerealiseerde verkoopwinst; ongerealiseerde koerswinst onbelast tot verkoop)",
    }


def get_available_tax_years(transactions: list[dict]) -> list[int]:
    """Toekomstbestendige jaarkeuze: van vroegste transactiejaar (max 2025) t/m huidig jaar + 6 (minstens 2032)."""
    today_y = date.today().year
    tx_years = [tx["date"].year for tx in transactions if tx.get("date")]
    min_y = min(2025, min(tx_years)) if tx_years else 2025
    max_y = max(today_y + 6, 2032)
    return list(range(max_y, min_y - 1, -1))


def extract_year_ledger_summary(transactions: list[dict], year: int) -> dict:
    """
    Haalt voor een specifiek belastingjaar uit het grootboek:
      - Netto stortingen (inclusief orderkosten)
      - Bruto & netto dividend + bronbelasting
      - Gerealiseerde koerswinst/-verlies (via Average Cost Basis) voor de 2029+ winstbelasting
    """
    buys = sells = divs_gross = divs_tax = realized_gain_year = 0.0
    ledgers: dict[str, dict[str, float]] = {}

    for tx in sorted(transactions, key=lambda x: (x["date"], x.get("id", 0))):
        tt = tx["tx_type"]
        if tt == "MIGRATION":
            continue
        dt = tx["date"]
        t = tx["ticker"]
        sh = float(tx.get("shares", 0.0))
        amt = abs(float(tx.get("amount_eur", 0.0)))
        fee = abs(float(tx.get("fee_eur", 0.0)))
        tax = abs(float(tx.get("tax_eur", 0.0)))

        L = ledgers.setdefault(t, {"shares": 0.0, "cost": 0.0})

        if tt == "BUY":
            L["shares"] += abs(sh)
            L["cost"] += amt + fee
            if dt.year == year:
                buys += amt + fee
        elif tt == "SELL":
            s_sold = abs(sh)
            proceeds = max(0.0, amt - fee)
            if L["shares"] > 1e-8:
                avg_c = L["cost"] / L["shares"]
                eff_sold = min(s_sold, L["shares"])
                cost_rem = avg_c * eff_sold
                L["shares"] = max(0.0, L["shares"] - s_sold)
                L["cost"] = max(0.0, L["cost"] - cost_rem)
                pnl = proceeds - cost_rem
            else:
                pnl = proceeds
            if L["shares"] < 1e-6:
                L["shares"] = 0.0
                L["cost"] = 0.0
            if dt.year == year:
                sells += proceeds
                realized_gain_year += pnl
        elif tt == "DIVIDEND":
            if dt.year == year:
                divs_gross += amt
                divs_tax += tax
        elif tt in ("SPLIT", "REVERSE_SPLIT"):
            L["shares"] = max(0.0, L["shares"] + sh)

    return {
        "buys_eur": round(buys, 2),
        "sells_eur": round(sells, 2),
        "net_deposits_eur": round(buys - sells, 2),
        "realized_gain_eur": round(realized_gain_year, 2),
        "dividends_gross_eur": round(divs_gross, 2),
        "dividends_tax_eur": round(divs_tax, 2),
        "dividends_net_eur": round(max(0.0, divs_gross - divs_tax), 2),
        "dividends_eur": round(divs_gross, 2),
    }


def _split_adjust_txs_for_valuation(transactions: list[dict]) -> list[dict]:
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


# =====================================================================
# 2. BOX 3 CALCULATOR: OVERBRUGGING (t/m 2028) & WINSTBELASTING (2029+)
# =====================================================================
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
    custom_params: dict | None = None,
) -> dict:
    """Overbruggingswet (t/m 2028): Forfaitair vs. Tegenbewijsregeling."""
    p = get_box3_year_defaults(year)
    if custom_params:
        p.update(custom_params)

    mult = 2 if has_partner else 1
    vrijstelling_tot = p["vrijstelling_pp"] * mult
    schuldendrempel_tot = p["schuldendrempel_pp"] * mult
    tarief = float(p["tarief"])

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

    koerswinst_beleggingen = (beleggingen_dec31 - beleggingen_jan1) - netto_stortingen
    werkelijk_rendement = koerswinst_beleggingen + ontvangen_dividend + ontvangen_rente - betaalde_schuldrente
    tax_werkelijk = max(0.0, werkelijk_rendement) * tarief

    optimal_tax = min(tax_forfaitair, tax_werkelijk)
    best_regime = "Tegenbewijs (Werkelijk)" if tax_werkelijk < tax_forfaitair else "Forfaitair Stelsel"

    avg_bel = max(1.0, beleggingen_jan1 + (0.5 * netto_stortingen))
    bel_real_pct = ((koerswinst_beleggingen + ontvangen_dividend) / avg_bel * 100.0) if (beleggingen_jan1 > 0 or beleggingen_dec31 > 0) else 0.0
    spaar_real_pct = (ontvangen_rente / spaargeld_jan1 * 100.0) if spaargeld_jan1 > 0 else 0.0
    tot_forf_pct = (forfaitair_rendement / rendementsgrondslag * 100.0) if rendementsgrondslag > 0 else 0.0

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
        "vrijstelling_tot": round(vrijstelling_tot, 2),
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
        "tot_forf_pct": round(tot_forf_pct, 2),
        "warnings": warnings,
    }


def calculate_box3_winstbelasting(
    year: int,
    has_partner: bool,
    gerealiseerde_koerswinst: float,
    ontvangen_dividend: float,
    ontvangen_rente: float,
    betaalde_schuldrente: float = 0.0,
    ongerealiseerde_koerswinst: float = 0.0,
    verliesverrekening_voorgaand: float = 0.0,
    custom_params: dict | None = None,
) -> dict:
    """
    Nieuwe Box 3 Vermogenswinstbelasting (2029+, besluit Eerste Kamer):
      - Belast: direct rendement (dividend + rente − schuldrente) + gerealiseerde verkoopwinst
      - Onbelast tot verkoop: ongerealiseerde koerswinst op aangehouden aandelen/ETF's
      - Inclusief heffingsvrij resultaat (p.p., dubbel met fiscaal partner) & verliesverrekening
    """
    p = get_box3_year_defaults(year)
    if custom_params:
        p.update(custom_params)

    mult = 2 if has_partner else 1
    hvr_tot = float(p.get("heffingsvrij_resultaat_pp", 1800.0)) * mult
    tarief = float(p.get("tarief", 0.36))

    direct_rendement = ontvangen_dividend + ontvangen_rente - betaalde_schuldrente
    totaal_gerealiseerd_inkomen = direct_rendement + gerealiseerde_koerswinst

    na_verliesverrekening = totaal_gerealiseerd_inkomen - max(0.0, verliesverrekening_voorgaand)
    nieuw_carryforward_verlies = abs(na_verliesverrekening) if na_verliesverrekening < 0 else 0.0

    belastbaar_resultaat = max(0.0, na_verliesverrekening - hvr_tot)
    tax_winstbelasting = belastbaar_resultaat * tarief

    aanwas_inkomen = direct_rendement + gerealiseerde_koerswinst + ongerealiseerde_koerswinst - max(0.0, verliesverrekening_voorgaand)
    tax_aanwas_ref = max(0.0, aanwas_inkomen - hvr_tot) * tarief
    uitgestelde_belasting = max(0.0, tax_aanwas_ref - tax_winstbelasting)

    return {
        "status_note": p["status_note"],
        "hvr_tot": round(hvr_tot, 2),
        "tarief_pct": round(tarief * 100.0, 1),
        "direct_rendement": round(direct_rendement, 2),
        "gerealiseerde_koerswinst": round(gerealiseerde_koerswinst, 2),
        "totaal_gerealiseerd_inkomen": round(totaal_gerealiseerd_inkomen, 2),
        "belastbaar_resultaat": round(belastbaar_resultaat, 2),
        "tax_winstbelasting": round(tax_winstbelasting, 2),
        "nieuw_carryforward_verlies": round(nieuw_carryforward_verlies, 2),
        "tax_aanwas_ref": round(tax_aanwas_ref, 2),
        "uitgestelde_belasting": round(uitgestelde_belasting, 2),
    }


# =====================================================================
# 3. FIRE SIMULATOR MET 2029+ VERMOGENSWINSTBELASTING (REALISATIE)
# =====================================================================
def simulate_fire_with_tax_drag(
    start_capital: float,
    monthly_deposit: float,
    current_age: int,
    years: int,
    expected_return_pct: float,
    dividend_yield_pct: float = 1.2,
    annual_turnover_pct: float = 5.0,
    has_partner: bool = True,
    tax_rate: float = 0.36,
    heffingsvrij_resultaat_pp: float = 1800.0,
    forf_beleggen_pct: float = 6.00,
    hvv_pp: float = 59357.0,
) -> pd.DataFrame:
    """
    Vergelijkt vermogensopbouw onder het aangenomen 2029+ Vermogenswinststelsel:
      - T/m 2028: Overbruggingswet (forfaitair 6,00% op beleggingen).
      - Per 1 jan 2029: Fiscale step-up (kostprijs = marktwaarde op 1-1-2029).
      - Vanaf 2029: Alleen dividend + tussentijds gerealiseerde verkoopwinst (turnover) worden
        jaarlijks belast (boven heffingsvrij resultaat). Ongerealiseerde koerswinst compoundt bruto door.
      - Berekent portefeuillewaarde, netto waarde na latente belastingclaim, echte netto 4%-opname
        én ter vergelijking het verworpen aanwasstelsel.
    """
    start_year = date.today().year
    mult = 2 if has_partner else 1
    hvv_forf = hvv_pp * mult
    hvr_2029 = heffingsvrij_resultaat_pp * mult

    r_tot = expected_return_pct / 100.0
    r_div = min(r_tot, max(0.0, dividend_yield_pct / 100.0))
    r_price = max(0.0, r_tot - r_div)
    turnover = max(0.0, min(1.0, annual_turnover_pct / 100.0))
    annual_add = monthly_deposit * 12.0

    v_inleg = start_capital
    v_bruto = start_capital
    v_forf = start_capital
    v_aanwas = start_capital

    v_winst = start_capital
    cost_basis = start_capital
    step_up_done = (start_year >= 2029)
    cum_tax_winst = 0.0

    rows = []
    for y in range(1, years + 1):
        cal_year = start_year + y
        age = current_age + y

        # 1. Eigen inleg & Bruto (0% Box 3)
        v_inleg += annual_add
        v_bruto = (v_bruto + annual_add * 0.5) * (1.0 + r_tot) + annual_add * 0.5

        # 2. Referentie: Huidig Forfaitair stelsel doorgerekend
        jan1_f = v_forf
        gr_f = max(0.0, jan1_f - hvv_forf)
        aand_f = (gr_f / jan1_f) if jan1_f > 0 else 0.0
        tax_f = (jan1_f * (forf_beleggen_pct / 100.0) * aand_f) * tax_rate
        v_forf = (v_forf + annual_add * 0.5) * (1.0 + r_tot) + annual_add * 0.5 - tax_f

        # 3. Referentie: Verworpen 2029+ Aanwasstelsel
        jan1_a = v_aanwas
        gain_a = (jan1_a + annual_add * 0.5) * r_tot
        if cal_year >= 2029:
            tax_a = max(0.0, gain_a - hvr_2029) * tax_rate
        else:
            gr_a = max(0.0, jan1_a - hvv_forf)
            aand_a = (gr_a / jan1_a) if jan1_a > 0 else 0.0
            tax_a = (jan1_a * (forf_beleggen_pct / 100.0) * aand_a) * tax_rate
        v_aanwas = jan1_a + annual_add + gain_a - tax_a

        # 4. AANGENOMEN NL PAD: 2029+ VERMOGENSWINSTBELASTING (Realisatie)
        if cal_year < 2029:
            jan1_w = v_winst
            gr_w = max(0.0, jan1_w - hvv_forf)
            aand_w = (gr_w / jan1_w) if jan1_w > 0 else 0.0
            tax_w = (jan1_w * (forf_beleggen_pct / 100.0) * aand_w) * tax_rate
            v_winst = (v_winst + annual_add * 0.5) * (1.0 + r_tot) + annual_add * 0.5 - tax_w
            cost_basis = v_winst  # Fiscale step-up op 1 jan 2029
            cum_tax_winst += tax_w
        else:
            if not step_up_done:
                cost_basis = v_winst
                step_up_done = True

            avg_base = v_winst + (annual_add * 0.5)
            div_income = avg_base * r_div
            price_gain = avg_base * r_price

            v_pre_tax = v_winst + annual_add + price_gain + div_income
            cost_basis += annual_add

            unrealized_pool = max(0.0, (v_pre_tax - div_income) - cost_basis)
            realized_gain = unrealized_pool * turnover

            taxable_yr = max(0.0, (div_income + realized_gain) - hvr_2029)
            tax_w = taxable_yr * tax_rate
            cum_tax_winst += tax_w

            v_winst = v_pre_tax - tax_w
            cost_basis = min(v_winst, cost_basis + (div_income + realized_gain - tax_w))

        latent_gain = max(0.0, v_winst - cost_basis)
        latent_tax = latent_gain * tax_rate if cal_year >= 2029 else 0.0
        v_winst_net = v_winst - latent_tax

        # Echte netto 4%-opname per maand bij geleidelijke verkoop onder winstbelasting
        gross_4pct_yr = v_winst * 0.04
        gain_ratio = (latent_gain / v_winst) if v_winst > 0 else 0.0
        taxable_on_4pct = max(0.0, (gross_4pct_yr * gain_ratio) - (hvr_2029 if cal_year >= 2029 else 0.0))
        net_4pct_mnd = (gross_4pct_yr - (taxable_on_4pct * tax_rate)) / 12.0 if cal_year >= 2029 else (gross_4pct_yr / 12.0)

        rows.append({
            "Jaar": cal_year,
            "Leeftijd": age,
            "Eigen Inleg (€)": round(v_inleg, 0),
            "Bruto (Zonder Box 3)": round(v_bruto, 0),
            "Huidig Forfaitair": round(v_forf, 0),
            "2029+ Winstbelasting (Portefeuille)": round(v_winst, 0),
            "2029+ Winstbelasting (Netto na claim)": round(v_winst_net, 0),
            "Verworpen: 2029+ Aanwas": round(v_aanwas, 0),
            "Latente Claim (€)": round(latent_tax, 0),
            "Betaalde Box 3 (€)": round(cum_tax_winst, 0),
            "Netto 4% Opname (€/mnd)": round(net_4pct_mnd, 0),
        })

    return pd.DataFrame(rows)
