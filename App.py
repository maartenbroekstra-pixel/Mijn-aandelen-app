import json
import time
from datetime import datetime, date, timedelta
import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
import streamlit_authenticator as stauth
import yfinance as yf

from config import (
    COUNTRY_COLORS,
    KNOWN_TICKER_META,
    MATTE_COLORS,
    PLOTLY_CONFIG,
    SECTOR_COLORS,
)
from storage import (
    add_manual_transaction,
    delete_transaction,
    export_backup_json,
    get_effective_isin_map,
    import_backup_dict,
    init_db,
    load_custom_isin_map,
    load_settings,
    load_thesis_map,
    load_tr_cash_summary,
    load_transactions,
    load_wishlist,
    parse_tr_csv,
    remap_ticker_in_transactions,
    save_custom_isin_map,
    save_settings,
    save_thesis,
    save_tr_cash_summary,
    save_wishlist,
    upsert_transactions,
)
from market_data import (
    fetch_batch_quotes,
    fetch_earnings_history,
    fetch_fundamentals,
    fetch_historical_prices_and_fx,
    get_currency_rate,
    search_yahoo_tickers,
)
from analytics import (
    compute_acb_positions,
    compute_correlation_clusters,
    compute_dca_plan,
    compute_historical_performance_and_benchmark,
    compute_lookthrough_allocations,
    compute_portfolio_rating,
    compute_quality_scorecard,
    compute_reverse_dcf,
    compute_sensitivity_matrix,
    compute_stocks_vs_own_etfs,
    compute_xirr,
)
from tax_fire import (
    calculate_box3_comparison,
    calculate_box3_winstbelasting,
    estimate_portfolio_value_on_date,
    extract_year_ledger_summary,
    get_available_tax_years,
    get_box3_year_defaults,
    simulate_fire_with_tax_drag,
)


# =====================================================================
# 1. PAGINA-CONFIGURATIE, STYLING & AUTHENTICATIE
# =====================================================================
st.set_page_config(page_title="Aandelen Cockpit Pro", layout="wide", page_icon="📈", initial_sidebar_state="expanded")

st.markdown(
    """
    <style>
        .block-container { padding-top: 1.4rem; padding-bottom: 2.5rem; }
        div[data-testid="stMetric"] {
            background-color: rgba(128, 128, 128, 0.06);
            border: 1px solid rgba(128, 128, 128, 0.16);
            padding: 13px 15px; border-radius: 12px;
        }
        div[data-testid="stMetricLabel"] > div {
            font-size: 0.78rem !important; font-weight: 700 !important;
            text-transform: uppercase; letter-spacing: 0.03em; opacity: 0.82;
        }
        div[data-testid="stMetricValue"] > div { font-size: 1.38rem !important; font-weight: 800 !important; }
        .score-badge {
            display: flex; align-items: center; justify-content: center;
            width: 88px; height: 88px; border-radius: 50%;
            font-size: 28px; font-weight: 800; margin: auto;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

init_db()

auth_user = st.secrets.get("AUTH_USER", "admin")
auth_name = st.secrets.get("AUTH_NAME", "Portfolio Beheerder")
auth_hash = st.secrets.get("AUTH_HASH", "")
cookie_key = st.secrets.get("COOKIE_KEY", "random_secure_cookie_key_987654321")

credentials = {"usernames": {auth_user: {"name": auth_name, "password": auth_hash}}}
authenticator = stauth.Authenticate(credentials, "portfolio_dashboard_cookie", cookie_key, cookie_expiry_days=30)
authenticator.login(location="main")


def render_help_button(label: str, markdown_body: str) -> None:
    with st.popover(f"❓ {label}"):
        st.markdown(markdown_body)


def render_earnings_chart(earnings_list: list[dict], title: str, key: str) -> None:
    if not earnings_list:
        st.info("Geen kwartaal-earnings bekend voor deze positie.")
        return
    st.markdown(f"##### {title}")
    df_e = pd.DataFrame(earnings_list)
    x_lbl = df_e["quarter_label"]
    colors = [MATTE_COLORS["green"] if r >= e else MATTE_COLORS["red"] for r, e in zip(df_e["reported"], df_e["estimate"])]

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=x_lbl, y=df_e["estimate"], name="Verwachting", mode="markers+lines",
        line=dict(dash="dot", color=MATTE_COLORS["grey"], width=2.2),
        marker=dict(size=10, color=MATTE_COLORS["grey"]),
    ))
    fig.add_trace(go.Scatter(
        x=x_lbl, y=df_e["reported"], name="Werkelijk EPS", mode="markers+lines+text",
        text=[f"{v:.2f}" for v in df_e["reported"]], textposition="top center",
        line=dict(color=MATTE_COLORS["blue"], width=2.8),
        marker=dict(size=13, color=colors, symbol="diamond"),
    ))
    fig.update_layout(
        height=270, margin=dict(t=35, b=15, l=10, r=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.04, xanchor="right", x=1),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", hovermode="x unified",
    )
    fig.update_xaxes(fixedrange=True, type="category")
    fig.update_yaxes(fixedrange=True, gridcolor="rgba(128,128,128,0.15)")
    st.plotly_chart(fig, use_container_width=True, config=PLOTLY_CONFIG, key=key)


def render_dashboard() -> None:
    settings = load_settings()
    transactions = load_transactions()
    wishlist = load_wishlist()
    thesis_map = load_thesis_map()
    tr_cash_summary = load_tr_cash_summary()

    if "search_results" not in st.session_state:
        st.session_state["search_results"] = []

    # =================================================================
    # SIDEBAR: BELEID, TIJDSLOT-KOERSEN, CSV IMPORT & BACKUP
    # =================================================================
    st.sidebar.markdown(f"### 👤 {st.session_state.get('name', auth_name)}")
    authenticator.logout("Uitloggen", "sidebar")
    st.sidebar.divider()

    with st.sidebar.expander("🎯 Portefeuillebeleid & Koersbron", expanded=False):
        with st.form("policy_form"):
            s_cash = st.number_input(
                "Vrije Cash / Spaarbuffer (€)",
                0.0, 5_000_000.0, float(settings["cash_eur"]), 100.0,
                help="Wordt bij CSV-import automatisch gevuld met je actuele Trade Republic cashsaldo.",
            )
            s_etf = st.slider("Doelweging Core All-World ETF (%)", 0, 100, int(settings["target_etf_pct"]))
            s_cap = st.slider("Max Cap per los aandeel (%)", 3, 30, int(settings["max_position_cap_pct"]))
            s_dca = st.number_input("Standaard Wekelijkse DCA (€)", 0.0, 10000.0, float(settings["weekly_dca_eur"]), 25.0)
            s_fees = st.checkbox("Transactiekosten meerekenen in Buy-in", value=bool(settings.get("include_fees_in_cost", True)))
            s_xetra = st.checkbox(
                "Slimme EU/US Koersselectie (Xetra overdag, US na 15:30)",
                value=bool(settings.get("prefer_eur_xetra", True)),
                help="Pakt tussen 08:00 en 15:30 CET directe EUR-noteringen (Xetra), en schakelt tijdens Wall Street (15:30-22:30 CET) over op live US-koersen × EUR/USD.",
            )
            if st.form_submit_button("💾 Beleid Opslaan", use_container_width=True):
                settings.update({
                    "cash_eur": s_cash,
                    "target_etf_pct": float(s_etf),
                    "max_position_cap_pct": float(s_cap),
                    "weekly_dca_eur": s_dca,
                    "include_fees_in_cost": s_fees,
                    "prefer_eur_xetra": s_xetra,
                })
                save_settings(settings)
                st.cache_data.clear()
                st.toast("Beleid opgeslagen!", icon="✅")
                st.rerun()

    st.sidebar.markdown("#### 📂 Trade Republic CSV Import")
    up_csv = st.sidebar.file_uploader("Upload Trade Republic CSV", type=["csv"])
    replace_csv = st.sidebar.checkbox(
        "Vervang oude transacties volledig",
        value=False,
        help="Aan bij een schone her-import; uit = slimme merge.",
    )
    if up_csv and st.sidebar.button("📥 Verwerk CSV", type="primary", use_container_width=True):
        try:
            parsed_txs, unmapped, cash_sum = parse_tr_csv(up_csv)
            added, skipped = upsert_transactions(parsed_txs, replace_all=replace_csv)
            if cash_sum:
                save_tr_cash_summary(cash_sum)
                if cash_sum.get("current_cash_eur", 0.0) > 0:
                    settings["cash_eur"] = float(cash_sum["current_cash_eur"])
                    save_settings(settings)
            st.sidebar.success(
                f"{added} transacties verwerkt ({skipped} duplicaten). "
                f"TR spaarsaldo: € {cash_sum.get('current_cash_eur', 0.0):,.2f}."
            )
            if unmapped:
                st.sidebar.warning(f"Onbekende ISIN's (koppel in Tab Posities): {', '.join(unmapped)}")
            time.sleep(0.5)
            st.rerun()
        except Exception as e:
            st.sidebar.error(f"CSV-fout: {e}")

    st.sidebar.divider()
    st.sidebar.download_button(
        "⬇️ Download Volledige JSON-Backup",
        data=export_backup_json(),
        file_name=f"aandelen_cockpit_{datetime.now().strftime('%Y%m%d')}.json",
        mime="application/json",
        use_container_width=True,
    )
    up_json = st.sidebar.file_uploader("⬆️ Herstel JSON-Backup", type=["json"])
    if up_json and st.sidebar.button("📂 Herstel Backup", use_container_width=True):
        try:
            import_backup_dict(json.load(up_json), replace_tx=True)
            st.toast("Backup volledig hersteld!", icon="✅")
            time.sleep(0.5)
            st.rerun()
        except Exception as e:
            st.sidebar.error(f"Herstelfout: {e}")

    st.sidebar.divider()
    if st.sidebar.button("🔄 Live Koersen Verversen", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    # =================================================================
    # CENTRALE DATA-AGGREGATIE
    # =================================================================
    all_tx_tickers = tuple(sorted({t["ticker"] for t in transactions if t.get("ticker")}))
    wish_tickers = tuple(sorted({w["ticker"] for w in wishlist if w.get("ticker")}))
    all_quote_tickers = tuple(sorted(set(all_tx_tickers) | set(wish_tickers)))
    prefer_xetra = bool(settings.get("prefer_eur_xetra", True))

    quotes = {}
    if all_quote_tickers:
        with st.spinner("⚡ Live koersen & EUR-wisselkoersen synchroniseren..."):
            quotes = fetch_batch_quotes(all_quote_tickers, prefer_eur_xetra=prefer_xetra)

    include_fees = bool(settings.get("include_fees_in_cost", True))
    acb = compute_acb_positions(transactions, quotes, include_fees=include_fees)
    positions = acb["positions"]
    total_val = acb["total_val_eur"]
    cash_eur = float(settings.get("cash_eur", 0.0))
    xirr_pct = compute_xirr(transactions, total_val, include_fees=include_fees)
    regions, sectors, currencies = compute_lookthrough_allocations(positions)
    yield_pct_port = (acb["total_expected_div_eur"] / total_val * 100.0) if total_val > 0 else 1.2

    wishlist_hits = []
    for w in wishlist:
        q = quotes.get(w["ticker"]) or {}
        lp = float(q.get("live_price", 0.0))
        tb = float(w.get("target_buy", 0.0))
        if tb > 0 and lp > 0 and lp <= tb * 1.03:
            wishlist_hits.append({
                "Ticker": w["ticker"],
                "Naam": q.get("name", w["name"]),
                "Koers": f"{lp:.2f} {q.get('currency', w['currency'])}",
                "Koopdoel": f"{tb:.2f}",
                "Status": "🟢 IN KOOPZONE" if lp <= tb else "🟠 BIJNA (<3%)",
            })

    tabs = st.tabs([
        "🎯 Cockpit & DCA",
        "📋 Posities & TR-Check",
        "🔬 Kwaliteit & Reverse-DCF",
        "⚡ Rating, Benchmark & Wishlist",
        "🇳🇱 Box 3 & FIRE",
    ])

    # -----------------------------------------------------------------
    # TAB 1: COCKPIT & WEKELIJKSE DCA-ASSISTENT
    # -----------------------------------------------------------------
    with tabs[0]:
        if acb["missing_price_tickers"]:
            st.error(
                f"⚠️ **Ontbrekende koers gedetecteerd:** Voor deze posities kon geen koers worden opgehaald (staan op € 0): "
                f"**{', '.join(acb['missing_price_tickers'])}**. Koppel ze in Tab *Posities & TR-Check*."
            )

        if not positions:
            st.info("👋 Upload links je **Trade Republic CSV** (of een **JSON-backup**) om direct je portefeuille en DCA-plan te zien.")
        else:
            render_help_button(
                "Uitleg: waar kijk ik naar op deze pagina?",
                f"""
**Zo lees je de 4 kaarten in gewone taal:**
* **Belegd Vermogen (Brokerage):** De actuele marktwaarde van je openstaande aandelen en ETF's (**€ {total_val:,.2f}**), zonder uitgekeerd cash-dividend — net zoals Trade Republic onder *Brokerage* toont.
* **Incl. Netto Dividend:** Je belegd vermogen plus al je netto ontvangen dividenden (**€ {acb['total_dividends_eur']:,.2f}**), samen **€ {total_val + acb['total_dividends_eur']:,.2f}**.
* **Totaal Rendement (TR Max-stijl):** Alle winst samen (openstaande koerswinst + gerealiseerde verkoopwinst + netto dividend) gedeeld door je netto eigen inleg.
* **XIRR (% per jaar):** Je echte *jaargemiddelde* rendement, rekening houdend met elke stortingsdatum. Beleg je langer dan 1 jaar, dan ligt dit jaarcijfer vanzelf lager dan het cumulatieve totaalpercentage.
* **Ongerealiseerde Koerswinst:** Alleen de koerswinst op de stukken die je *nu* bezit t.o.v. je gemiddelde Buy-in (excl. dividend).
* **Verwacht Dividend / Jaar:** **Yield** is t.o.v. de huidige koers; **YoC (Yield on Cost)** is t.o.v. wat jij er zelf voor betaald hebt.
                """,
            )

            tr_unr_pct = (acb["total_unrealized_eur"] / acb["total_open_cost_eur"] * 100.0) if acb["total_open_cost_eur"] > 0 else 0.0
            yoc_pct = (acb["total_expected_div_eur"] / acb["total_open_cost_eur"] * 100.0) if acb["total_open_cost_eur"] > 0 else 0.0

            k1, k2, k3, k4 = st.columns(4)
            k1.metric(
                "Belegd Vermogen (Brokerage)",
                f"€ {total_val:,.2f}",
                delta=f"TR Cash: € {cash_eur:,.0f} | Incl. div: € {total_val + acb['total_dividends_eur']:,.0f}" if cash_eur > 0 else f"Incl. netto div: € {total_val + acb['total_dividends_eur']:,.0f}",
                delta_color="off",
            )
            k2.metric(
                "Totaal Rendement (TR Max-stijl)",
                f"€ {acb['total_wealth_gain_eur']:+,.2f}",
                delta=f"{acb['total_cum_return_pct']:+.2f}% cumulatief" + (f" | XIRR {xirr_pct:+.1f}%/jr" if xirr_pct is not None else ""),
            )
            k3.metric(
                "Ongerealiseerde Koerswinst",
                f"€ {acb['total_unrealized_eur']:+,.2f}",
                delta=f"{tr_unr_pct:+.2f}% op Buy-in (excl. div)",
            )
            k4.metric(
                "Verwacht Dividend / Jaar",
                f"€ {acb['total_expected_div_eur']:,.2f}",
                delta=f"Yield {yield_pct_port:.2f}% | YoC {yoc_pct:.2f}%",
                delta_color="off",
            )

            st.divider()
            dca_l, dca_r = st.columns([1.2, 1.8])
            with dca_l:
                st.markdown("#### 🧭 Wekelijkse DCA- & Cap-Assistent")
                render_help_button(
                    "Hoe werkt de DCA-Assistent?",
                    """
Vul het bedrag in dat je deze week of maand wilt beleggen. De assistent houdt je aan je eigen spelregels (in het zijmenu):
* **Core ETF-doel:** Zakt je All-World ETF onder je doelweging, dan adviseert de app om eerst een deel naar je ETF te sturen.
* **Max Cap:** Groeit een los aandeel boven je limiet, dan krijg je een seintje om daar niet bij te storten.
                    """,
                )
                deposit_now = st.number_input("Te beleggen bedrag deze week/maand (€)", 0.0, 50000.0, float(settings["weekly_dca_eur"]), 25.0)
                plan = compute_dca_plan(
                    positions,
                    deposit_eur=deposit_now,
                    target_etf_pct=float(settings["target_etf_pct"]),
                    max_cap_pct=float(settings["max_position_cap_pct"]),
                    wishlist_in_zone=wishlist_hits,
                )
                c_e1, c_e2 = st.columns(2)
                c_e1.metric("Advies → Core ETF", f"€ {plan['recommended_etf_eur']:,.0f}", f"Nu {plan['curr_etf_pct']:.1f}% / doel {plan['target_etf_pct']:.0f}%", delta_color="off")
                c_e2.metric("Advies → Losse Aandelen", f"€ {plan['recommended_stocks_eur']:,.0f}", f"Max cap {settings['max_position_cap_pct']:.0f}% / positie", delta_color="off")

                if plan["over_cap"]:
                    warn_txt = ", ".join(f"**{x['Ticker']}** ({x['Weging (%)']:.1f}%, +€{x['Te veel (€)']:,.0f})" for x in plan["over_cap"])
                    st.warning(f"⚠️ Boven je {settings['max_position_cap_pct']:.0f}%-cap (niet bijstorten / overweeg trimmen): {warn_txt}")
                else:
                    st.success(f"✅ Alle losse aandelen blijven netjes binnen je {settings['max_position_cap_pct']:.0f}%-cap.")

            with dca_r:
                st.markdown("##### Onderwogen Posities (Ruimte binnen Cap) & Wishlist-kansen")
                if plan["candidates"]:
                    st.dataframe(pd.DataFrame(plan["candidates"]), use_container_width=True, hide_index=True)
                if plan["wishlist_hits"]:
                    st.markdown("🎯 **Wishlist-aandelen in of nabij je koopzone:**")
                    st.dataframe(pd.DataFrame(plan["wishlist_hits"]), use_container_width=True, hide_index=True)

            st.divider()
            st.markdown("#### 🌍 Echte Spreiding (Look-Through) & Valuta-Exposure")
            render_help_button(
                "Wat betekent Look-Through?",
                """
Een All-World ETF bestaat voor ca. 62% uit Amerikaanse bedrijven en ca. 25% uit Tech. **Look-Through** kijkt door je ETF heen en telt die onderliggende VS-, Tech- en Dollar-weging op bij je losse aandelen, zodat je je werkelijke spreiding ziet.
                """,
            )
            p1, p2, p3 = st.columns(3)

            def _donut(data_dict: dict, title: str, color_map: dict | None, key: str):
                items = sorted(data_dict.items(), key=lambda x: x[1], reverse=True)
                labels, vals = [k for k, _ in items], [v for _, v in items]
                colors = [color_map.get(k, "#64748B") for k in labels] if color_map else COUNTRY_COLORS[:len(labels)]
                fig = go.Figure(go.Pie(
                    labels=labels, values=vals, hole=0.56, textinfo="percent+label", textposition="inside",
                    marker=dict(colors=colors, line=dict(color="white", width=1.2)),
                    hovertemplate="<b>%{label}</b><br>€ %{value:,.0f} (%{percent})<extra></extra>",
                ))
                fig.update_layout(title=dict(text=title, font=dict(size=14)), showlegend=False, height=290, margin=dict(t=40, b=10, l=5, r=5), paper_bgcolor="rgba(0,0,0,0)")
                st.plotly_chart(fig, use_container_width=True, config=PLOTLY_CONFIG, key=key)

            with p1:
                _donut(regions, "Regio (Look-Through)", None, "lt_reg")
            with p2:
                _donut(sectors, "Sector (Look-Through)", SECTOR_COLORS, "lt_sec")
            with p3:
                _donut(currencies, "Effectieve Valuta-Exposure", None, "lt_cur")

            st.divider()
            c_tm, c_ev = st.columns([1.65, 1.35])
            with c_tm:
                st.markdown("##### 🗺️ Portfolio Treemap (% van je Totale Portefeuille)")
                hm_mode = st.radio("Kleur op basis van:", ["TR Winst (%)", "Dag %"], horizontal=True)
                df_tm = pd.DataFrame(positions)
                bound = 3.5 if hm_mode == "Dag %" else 35.0
                fig_tm = px.treemap(
                    df_tm, path=[px.Constant("Totale Portefeuille"), "Type", "Ticker"], values="Waarde (€)", color=hm_mode,
                    color_continuous_scale=["#EF4444", "#334155", "#10B981"], color_continuous_midpoint=0, range_color=[-bound, bound],
                    hover_data={"Naam": True, "Waarde (€)": ":,.2f", "TR Koerswinst (€)": ":+,.2f", "TR Winst (%)": ":+.1f", "Weging (%)": ":.1f"},
                )
                fig_tm.update_traces(
                    textinfo="label+percent root",
                    textfont=dict(size=13, color="white"),
                    hovertemplate="<b>%{customdata[0]} (%{label})</b><br>Waarde: € %{value:,.2f} (%{customdata[4]:.1f}% van totaal)<br>Koerswinst: € %{customdata[2]:+,.2f} (%{customdata[3]:+.1f}%)<extra></extra>",
                )
                fig_tm.update_layout(height=360, margin=dict(t=10, b=10, l=0, r=0), paper_bgcolor="rgba(0,0,0,0)")
                st.plotly_chart(fig_tm, use_container_width=True, config=PLOTLY_CONFIG, key="cockpit_tm")

            with c_ev:
                st.markdown("##### 📅 Verwachte Dividendkalender (EUR)")
                m_names = ["Jan", "Feb", "Mrt", "Apr", "Mei", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dec"]
                m_vals = [round(v, 2) for v in acb["monthly_div"].values()]
                fig_d = go.Figure(go.Bar(
                    x=m_names, y=m_vals, marker_color=MATTE_COLORS["green"],
                    text=[f"€{v:,.0f}" if v >= 1 else "" for v in m_vals], textposition="outside",
                ))
                fig_d.update_layout(height=210, margin=dict(t=20, b=10, l=5, r=5), plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
                fig_d.update_yaxes(fixedrange=True, range=[0, max(m_vals + [50]) * 1.28], gridcolor="rgba(128,128,128,0.15)")
                fig_d.update_xaxes(fixedrange=True)
                st.plotly_chart(fig_d, use_container_width=True, config=PLOTLY_CONFIG, key="cockpit_div")

                if acb["upcoming_events"]:
                    st.markdown("##### 🗓️ Aankomende Kwartaalcijfers")
                    st.dataframe(pd.DataFrame(acb["upcoming_events"][:6]), use_container_width=True, hide_index=True)

    # -----------------------------------------------------------------
    # TAB 2: POSITIES, TRADE REPUBLIC RECONCILIATIE & THESIS JOURNAL
    # -----------------------------------------------------------------
    with tabs[1]:
        st.subheader("📋 Posities & 1-op-1 Trade Republic Reconciliatie (EUR)")
        render_help_button(
            "Uitleg kolommen & verschilcheck met Trade Republic",
            """
* **Bron & Koers-tijd:** Laat zien welke beurs en welk tijdstip gebruikt is. Tussen 08:00 en 15:30 CET worden directe Xetra EUR-koersen gebruikt; zodra Wall Street open is (15:30–22:30 CET) schakelt de app automatisch over op live US-koersen × EUR/USD.
* **Buy-in (€):** Gemiddelde aankoopprijs per stuk (Average Cost Basis), gelijk aan Trade Republic.
* **TR Koerswinst (€) & %:** Ongerealiseerde koerswinst op je huidige stukken (excl. dividend).
* **Gerealiseerde Winst:** Alle gerealiseerde winst uit zowel deelverkopen (op nog open posities) als volledig verkochte (gesloten) posities.
* **Ontv. Div (€):** Netto ontvangen dividend na ingehouden bronbelasting.
            """,
        )

        if positions:
            unr_pct_t2 = (acb["total_unrealized_eur"] / acb["total_open_cost_eur"] * 100.0) if acb["total_open_cost_eur"] else 0.0
            r1, r2, r3, r4 = st.columns(4)
            r1.metric("TR Openstaande Inleg", f"€ {acb['total_open_cost_eur']:,.2f}", f"Netto bank-inleg: € {acb['total_net_invested_eur']:,.2f}", delta_color="off")
            r2.metric("TR Ongerealiseerde Winst", f"€ {acb['total_unrealized_eur']:+,.2f}", f"{unr_pct_t2:+.2f}% op Buy-in")
            r3.metric("Gerealiseerde Winst", f"€ {acb['total_realized_eur']:+,.2f}", f"Gesloten posities (incl. div): € {acb['closed_realized_eur']:+,.0f}", delta_color="off")
            r4.metric("Netto Ontvangen Dividend", f"€ {acb['total_dividends_eur']:,.2f}", f"Bruto: € {acb['total_dividends_gross_eur']:,.2f}", delta_color="off")

            with st.expander("🔍 TR-Verschilcheck: vergelijk direct met je Trade Republic app"):
                tr_app_val = st.number_input("Vul huidige Brokerage-waarde uit je TR-app in (€)", 0.0, 5_000_000.0, round(total_val, 2), 100.0)
                diff_tr = tr_app_val - total_val
                st.write(
                    f"**Verschil (TR minus deze app):** `€ {diff_tr:+,.2f}` ({(diff_tr / tr_app_val * 100 if tr_app_val > 0 else 0):+.2f}%).  \n"
                    "Kijk in de tabel hieronder vooral naar de kolommen **Koers (€)** en **Koers-tijd** naast je TR-app. "
                    "GDR's zoals Samsung (`SSUN.F`) of recente aankopen na je laatste CSV-export zijn veruit de meest voorkomende oorzaak van een restverschil."
                )

            df_pos = pd.DataFrame(positions)
            st.dataframe(
                df_pos[[
                    "Ticker", "Bron", "Koers-tijd", "Naam", "Type", "Aantal", "Buy-in (€)", "Open Inleg (€)",
                    "Koers (€)", "Waarde (€)", "TR Koerswinst (€)", "TR Winst (%)",
                    "Ontv. Div (€)", "Gerealiseerd (€)", "Weging (%)",
                ]],
                column_config={
                    "Aantal": st.column_config.NumberColumn(format="%.4f"),
                    "Buy-in (€)": st.column_config.NumberColumn(format="€ %.2f"),
                    "Open Inleg (€)": st.column_config.NumberColumn(format="€ %.2f"),
                    "Koers (€)": st.column_config.NumberColumn(format="€ %.2f"),
                    "Waarde (€)": st.column_config.NumberColumn(format="€ %.2f"),
                    "TR Koerswinst (€)": st.column_config.NumberColumn(format="€ %+.2f"),
                    "TR Winst (%)": st.column_config.NumberColumn(format="%+.2f%%"),
                    "Ontv. Div (€)": st.column_config.NumberColumn(format="€ %.2f"),
                    "Gerealiseerd (€)": st.column_config.NumberColumn(format="€ %+.2f"),
                    "Weging (%)": st.column_config.ProgressColumn(format="%.1f%%", min_value=0, max_value=max(25.0, float(df_pos["Weging (%)"].max()))),
                },
                use_container_width=True,
                hide_index=True,
            )

        st.divider()
        c_th, c_add = st.columns([1.4, 1.0])
        with c_th:
            st.markdown("#### 📓 Investment Thesis & Exit-Regels")
            if positions:
                sel_th_t = st.selectbox(
                    "Selecteer positie voor je thesis:",
                    options=[p["Ticker"] for p in positions],
                    format_func=lambda x: f"{x} — {next((p['Naam'] for p in positions if p['Ticker'] == x), x)}",
                )
                cur_n = thesis_map.get(sel_th_t, {})
                with st.form("thesis_form"):
                    why = st.text_area("Waarom bezit ik dit bedrijf? (Moat & kernhypothese)", value=cur_n.get("why_own", ""), height=75)
                    buy_r = st.text_input("Wanneer stort ik bij?", value=cur_n.get("buy_rule", ""), placeholder="Bijv. Bij Implied Growth < 8% of weging < 4%")
                    sell_r = st.text_input("Wanneer trim of verkoop ik?", value=cur_n.get("sell_rule", ""), placeholder="Bijv. Bij weging > 10% of als ROIC onder 12% zakt")
                    if st.form_submit_button("💾 Thesis Opslaan", use_container_width=True):
                        save_thesis(sel_th_t, why, buy_r, sell_r)
                        st.toast(f"Thesis voor {sel_th_t} opgeslagen!", icon="📓")
                        st.rerun()
            else:
                st.caption("Voeg eerst een positie toe om je investment thesis vast te leggen.")

        with c_add:
            st.markdown("#### ➕ Handmatige Transactie")
            with st.form("manual_tx_form"):
                mt_ticker = st.text_input("Ticker (bijv. ASML.AS, MSFT, WEBN.DE)").strip().upper()
                mt_type = st.selectbox("Type", ["BUY", "SELL", "DIVIDEND", "SPLIT"])
                mt_cls = st.selectbox("Categorie", ["STOCK", "FUND"])
                mt_date = st.date_input("Datum", value=date.today())
                mt_shares = st.number_input("Aantal aandelen (0 bij dividend)", 0.0, 100000.0, 1.0, 0.5, format="%.4f")
                mt_amt = st.number_input("Totaalbedrag in EUR (€)", 0.0, 1_000_000.0, 100.0, 10.0)
                if st.form_submit_button("📥 Transactie Toevoegen", use_container_width=True):
                    if mt_ticker:
                        add_manual_transaction(mt_date, mt_ticker, mt_type, mt_shares, mt_amt, asset_class=mt_cls)
                        st.toast(f"{mt_type} voor {mt_ticker} toegevoegd!", icon="✅")
                        st.rerun()

        with st.expander("🔧 ISIN → Yahoo Ticker Koppeling (nieuwe ISIN's of afwijkende beurs)"):
            mc1, mc2, mc3 = st.columns([1.4, 1.4, 0.8])
            map_isin = mc1.text_input("ISIN of huidige ticker", placeholder="Bijv. US7960508882")
            map_yf = mc2.text_input("Nieuwe Yahoo Ticker", placeholder="Bijv. SMSN.IL of MSF.DE")
            if mc3.button("Koppel", use_container_width=True):
                if map_isin.strip() and map_yf.strip():
                    cm = load_custom_isin_map()
                    cm[map_isin.strip().upper()] = map_yf.strip().upper()
                    save_custom_isin_map(cm)
                    n_upd = remap_ticker_in_transactions(map_isin, map_yf)
                    st.cache_data.clear()
                    st.success(f"Gekoppeld ({n_upd} transacties bijgewerkt)!")
                    st.rerun()
            st.json(get_effective_isin_map(), expanded=False)

        with st.expander(f"📜 Transactie-grootboek ({len(transactions)} transacties)"):
            if transactions:
                df_tx = pd.DataFrame(transactions)[["id", "tx_date", "ticker", "isin", "tx_type", "shares", "amount_eur", "fee_eur", "tax_eur", "source"]].sort_values("tx_date", ascending=False)
                st.dataframe(df_tx, use_container_width=True, hide_index=True)
                del_id = st.number_input("Verwijder transactie op ID", min_value=0, step=1, value=0)
                if del_id > 0 and st.button("🗑️ Verwijder ID"):
                    delete_transaction(int(del_id))
                    st.rerun()

    # -----------------------------------------------------------------
    # TAB 3: KWALITEIT (4 PIJLERS) & WATERDICHTE REVERSE-DCF ANALYSE
    # -----------------------------------------------------------------
    with tabs[2]:
        st.subheader("🔬 Kwaliteitsanalyse & Reverse-DCF Waardering")
        render_help_button(
            "Uitleg: Quality Score, Reverse-DCF & kerncijfers in lekentaal",
            """
**1. De 4-Pijler Quality Score (0–10)**
* **Winstgevendheid & Moat:** **ROIC** (>15% = sterk concurrentievoordeel) en **FCF-marge** (percentage van de omzet dat echte vrije cash wordt).
* **Balans & Veiligheid:** **Net Debt / EBITDA** (in hoeveel jaar het bedrijf zijn schuld kan aflossen; onder 1,5x is ijzersterk; negatief betekent meer cash dan schuld).
* **Groei:** Gemiddelde jaarlijkse groei van omzet en vrije kasstroom over 3 jaar.
* **Waardering:** **FCF Yield** (vrije kasstroom gedeeld door beurswaarde; hoger = goedkoper) en **Forward / Trailing P/E**.

**2. Wat is een Reverse-DCF?**
Rekent terug *hoe hard de vrije kasstroom de komende 10 jaar per jaar moet groeien* om de huidige beurskoers waar te maken. Ligt die ingeprijsde groei duidelijk lager dan de historische groei van het bedrijf, dan betaal je een aantrekkelijke prijs.
            """,
        )

        def _do_search():
            q = st.session_state.get("ticker_search_box", "").strip()
            if q:
                st.session_state["search_results"] = search_yahoo_tickers(q)

        sc1, sc2, sc3 = st.columns([2.5, 0.8, 2.0])
        with sc1:
            st.text_input("Zoek bedrijf of ticker:", key="ticker_search_box", on_change=_do_search, placeholder="Bijv. ASML, Microsoft, Hesai, Wolters Kluwer...")
        with sc2:
            st.write("")
            st.write("")
            st.button("🔍 Zoek", on_click=_do_search, use_container_width=True)
        with sc3:
            if positions:
                q_opts = ["-- Kies uit je Portfolio --"] + [f"{p['Ticker']} | {p['Naam']}" for p in positions]
                qp = st.selectbox("Snelkoppeling Portfolio:", q_opts)
                if qp != "-- Kies uit je Portfolio --":
                    st.session_state["search_results"] = [qp]

        if st.session_state["search_results"]:
            sel_opt = st.selectbox("Selecteer resultaat:", st.session_state["search_results"])
            sel_ticker = sel_opt.split(" | ")[0].strip()

            with st.spinner(f"5-laags fundamentals (Yahoo + FastInfo + Jaarrekening + Finviz) laden voor {sel_ticker}..."):
                fund = fetch_fundamentals(sel_ticker)

            info = fund["info"]
            curr = info.get("currency", "USD")
            price = float(info.get("currentPrice", 0.0))
            sym = "€" if curr == "EUR" else "$" if curr == "USD" else f"{curr} "
            eur_conv = get_currency_rate(curr, "EUR")
            scorecard = compute_quality_scorecard(fund)
            comp_name = info.get("longName") or info.get("shortName") or KNOWN_TICKER_META.get(sel_ticker, {}).get("name") or sel_ticker

            st.divider()
            h1, h2, h3 = st.columns([2.2, 1.1, 1.5])
            with h1:
                st.markdown(f"### {comp_name} ({sel_ticker})")
                st.caption(f"🏭 {info.get('sector')}  •  🌍 {info.get('country')}  •  💱 {curr}")
                if curr == "EUR":
                    st.markdown(f"#### € {price:,.2f}")
                else:
                    st.markdown(f"#### {sym}{price:,.2f}  *(ca. € {price * eur_conv:,.2f})*")
                lo52, hi52 = info.get("fiftyTwoWeekLow"), info.get("fiftyTwoWeekHigh")
                if lo52 and hi52 and hi52 > lo52 and price > 0:
                    pos52 = max(0.0, min(1.0, (price - lo52) / (hi52 - lo52)))
                    st.progress(pos52, text=f"52W Range: {sym}{lo52:,.2f} — {sym}{hi52:,.2f} ({pos52*100:.0f}%)")

            with h2:
                sc_tot = scorecard["total"]
                sc_col = MATTE_COLORS["green"] if sc_tot >= 7.2 else MATTE_COLORS["orange"] if sc_tot >= 5.5 else MATTE_COLORS["red"]
                st.markdown(
                    f'<div style="text-align:center;"><div class="score-badge" style="border:5px solid {sc_col}; color:{sc_col};">{sc_tot}</div>'
                    f'<div style="font-size:0.78rem; margin-top:6px; opacity:0.85;">Quality Score / 10<br>({scorecard["coverage_count"]}/{scorecard["coverage_total"]} cijfers)</div></div>',
                    unsafe_allow_html=True,
                )

            with h3:
                for p_lbl, p_sc in scorecard["pillars"].items():
                    if p_sc is not None:
                        st.progress(min(1.0, p_sc / 10.0), text=f"{p_lbl}: **{p_sc}/10**")
                    else:
                        st.progress(0.0, text=f"{p_lbl}: *Geen data*")

            with st.expander("➕ Toevoegen aan Wishlist"):
                with st.form("quick_wish_form"):
                    wc1, wc2, wc3 = st.columns([1.2, 2.0, 1.0])
                    w_tb = wc1.number_input(f"Koopdoel ({curr})", 0.0, 100000.0, round(price * 0.90, 2), 1.0)
                    w_nt = wc2.text_input("Notitie", placeholder="Bijv. Kopen als Implied Growth < 10%")
                    if wc3.form_submit_button("❤️ Bewaar", use_container_width=True):
                        wl = load_wishlist()
                        wl = [w for w in wl if w["ticker"] != sel_ticker]
                        wl.append({"ticker": sel_ticker, "name": comp_name, "target_buy": w_tb, "currency": curr, "notes": w_nt})
                        save_wishlist(wl)
                        st.toast(f"{sel_ticker} toegevoegd aan Wishlist!", icon="❤️")

            st.divider()
            st.markdown("#### 🧮 Interactieve Reverse-DCF (Wat prijst de markt vandaag in?)")
            auto_mcap = fund.get("market_cap")
            auto_fcf = fund.get("fcf_latest")

            with st.expander("✏️ Handmatige Reverse-DCF invoer / controle (in miljoenen)", expanded=(not auto_mcap or not auto_fcf or auto_fcf <= 0)):
                st.caption(
                    f"Automatisch gevonden — Beurswaarde: **{f'{sym}{auto_mcap/1e6:,.0f}M' if auto_mcap else 'N/A'}** ({fund.get('market_cap_src', 'N/A')}) | "
                    f"FCF: **{f'{sym}{auto_fcf/1e6:,.0f}M' if auto_fcf else 'N/A'}** ({fund.get('fcf_basis_note', '')}, jaarrekening {fund.get('statement_currency', curr)} → {curr})."
                )
                mo1, mo2 = st.columns(2)
                mcap_m = mo1.number_input(f"Beurswaarde ({curr}, in miljoenen)", 0.0, 20_000_000.0, round((auto_mcap or 0.0) / 1e6, 1), 100.0, key=f"mcap_{sel_ticker}")
                fcf_m = mo2.number_input(f"Free Cash Flow ({curr}, in miljoenen)", -1_000_000.0, 5_000_000.0, round((auto_fcf or 0.0) / 1e6, 1), 50.0, key=f"fcf_{sel_ticker}")

            eff_mcap = mcap_m * 1e6 if mcap_m > 0 else auto_mcap
            eff_fcf = fcf_m * 1e6 if fcf_m > 0 else auto_fcf

            if eff_mcap and eff_fcf and eff_fcf > 0:
                rc1, rc2, rc3, rc4 = st.columns([1.1, 1.1, 1.1, 1.5])
                disc_r = rc1.slider("Vereist Rendement (%/jr)", 7.0, 15.0, 10.0, 0.5)
                term_m = rc2.slider("Exit Multiple (na 10j)", 10.0, 30.0, 18.0, 1.0)
                implied_g = compute_reverse_dcf(eff_mcap, eff_fcf, discount_rate_pct=disc_r, terminal_multiple=term_m, years=10)
                hist_g = fund.get("fcf_cagr_3y") if fund.get("fcf_cagr_3y") is not None else fund.get("rev_cagr_3y")

                rc3.metric(
                    "Ingeprijsde FCF-groei",
                    f"{implied_g:+.1f}% / jr" if implied_g is not None else "N/A",
                    delta=f"Hist. groei: {hist_g:+.1f}%/jr" if hist_g is not None else "Geen hist. CAGR",
                    delta_color="off",
                )
                with rc4:
                    if implied_g is not None and hist_g is not None:
                        if implied_g < hist_g - 2.0:
                            st.success(f"🟢 **Aantrekkelijk ingeprijsd:** Markt rekent op {implied_g:.1f}% groei vs. {hist_g:.1f}% historisch.")
                        elif implied_g > hist_g + 4.0:
                            st.warning(f"🟠 **Hoge verwachtingen:** Markt eist {implied_g:.1f}%/jr groei t.o.v. {hist_g:.1f}% historisch.")
                        else:
                            st.info(f"⚖️ **Fair gewaardeerd:** Ingeprijsde groei ({implied_g:.1f}%) ligt in lijn met historie ({hist_g:.1f}%).")
                    elif implied_g is not None:
                        st.info(f"De huidige koers vereist **{implied_g:.1f}%** jaarlijkse FCF-groei over 10 jaar.")

                sens_df = compute_sensitivity_matrix(eff_mcap, eff_fcf, years=10)
                if sens_df is not None:
                    with st.expander("📊 Sensitivity Matrix (Vereist Rendement vs. Exit Multiple)"):
                        st.dataframe(sens_df, use_container_width=True, hide_index=True)
            else:
                st.info("Vul hierboven handmatig Beurswaarde en een positieve Free Cash Flow (in miljoenen) in om de Reverse-DCF alsnog te berekenen.")

            st.divider()
            st.markdown("#### 📊 Fundamentele Kerncijfers (incl. Bronvermelding)")
            m = fund["metrics"]
            specs = [
                ("ROIC", "roic", "{:.1f}%", "Rendement op geïnvesteerd kapitaal (>15% = sterk concurrentievoordeel)."),
                ("FCF Marge", "fcf_margin", "{:.1f}%", "Deel van de omzet dat vrije cash wordt."),
                ("FCF Yield", "fcf_yield", "{:.2f}%", "Vrije kasstroom gedeeld door beurswaarde. Hoger = goedkoper."),
                ("Net Debt / EBITDA", "net_debt_ebitda", "{:.2f}x", "Aantal jaar winst nodig om netto schuld af te lossen (<1,5x = sterk)."),
                ("Interest Coverage", "interest_coverage", "{:.1f}x", "Hoe vaak rente uit winst betaald kan worden."),
                ("Forward P/E", "forward_pe", "{:.1f}x", "Koers gedeeld door verwachte winst komend jaar."),
                ("Trailing P/E", "pe", "{:.1f}x", "Koers gedeeld door behaalde winst afgelopen jaar."),
                ("ROE", "roe", "{:.1f}%", "Rendement op eigen vermogen."),
                ("Netto Winstmarge", "margin", "{:.1f}%", "Nettowinst per euro omzet."),
                ("Debt / Equity", "de", "{:.2f}", "Schuld t.o.v. eigen vermogen."),
                ("Current Ratio", "cr", "{:.2f}", "Korte-termijn liquiditeit (>1,5 = ruim)."),
                ("Dividend Yield", "div", "{:.2f}%", "Jaarlijks dividend gedeeld door koers."),
            ]
            cols_m = st.columns(4)
            for i, (lbl, k, fmt, hlp) in enumerate(specs):
                v, src = m.get(k, (None, "N/A"))
                with cols_m[i % 4]:
                    st.metric(lbl, fmt.format(v) if v is not None else "N/A", delta=f"Bron: {src}", delta_color="off", help=hlp)

            st.divider()
            g_col, e_col = st.columns([1.65, 1.15])
            with g_col:
                per_map = {"3M": "3mo", "6M": "6mo", "1J": "1y", "3J": "3y", "5J": "5y"}
                p_lbl = st.radio("Koersperiode:", list(per_map.keys()), index=2, horizontal=True)
                hist_c = yf.Ticker(sel_ticker).history(period=per_map[p_lbl])
                if hist_c is not None and not hist_c.empty:
                    if hist_c.index.tz is not None:
                        hist_c.index = hist_c.index.tz_localize(None)
                    hist_c["SMA50"] = hist_c["Close"].rolling(50).mean()
                    hist_c["SMA200"] = hist_c["Close"].rolling(200).mean()
                    d_c = hist_c["Close"].diff()
                    rs = d_c.where(d_c > 0, 0.0).rolling(14).mean() / (-d_c.where(d_c < 0, 0.0)).rolling(14).mean().replace(0, np.nan)
                    hist_c["RSI"] = 100 - (100 / (1 + rs))

                    fig_p = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.06, row_heights=[0.74, 0.26])
                    fig_p.add_trace(go.Scatter(x=hist_c.index, y=hist_c["Close"], name="Koers", line=dict(color=MATTE_COLORS["blue"], width=2.4)), row=1, col=1)
                    if hist_c["SMA50"].notna().any():
                        fig_p.add_trace(go.Scatter(x=hist_c.index, y=hist_c["SMA50"], name="SMA 50", line=dict(color=MATTE_COLORS["green"], width=1.4, dash="dot")), row=1, col=1)
                    if hist_c["SMA200"].notna().any():
                        fig_p.add_trace(go.Scatter(x=hist_c.index, y=hist_c["SMA200"], name="SMA 200", line=dict(color=MATTE_COLORS["orange"], width=1.6, dash="dash")), row=1, col=1)
                    fig_p.add_trace(go.Scatter(x=hist_c.index, y=hist_c["RSI"], name="RSI(14)", line=dict(color=MATTE_COLORS["purple"], width=1.8)), row=2, col=1)
                    fig_p.add_hline(y=70, line_dash="dot", line_color=MATTE_COLORS["red"], row=2, col=1)
                    fig_p.add_hline(y=30, line_dash="dot", line_color=MATTE_COLORS["green"], row=2, col=1)
                    fig_p.update_layout(height=360, margin=dict(t=20, b=10, l=5, r=5), plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", hovermode="x unified", legend=dict(orientation="h", y=1.06))
                    fig_p.update_xaxes(fixedrange=True)
                    fig_p.update_yaxes(fixedrange=True, gridcolor="rgba(128,128,128,0.15)")
                    st.plotly_chart(fig_p, use_container_width=True, config=PLOTLY_CONFIG, key=f"an_chart_{sel_ticker}")

            with e_col:
                render_earnings_chart(fetch_earnings_history(sel_ticker), "Kwartaalcijfers (EPS Beat/Miss)", f"an_eps_{sel_ticker}")
                if fund.get("target_val") and price > 0:
                    up_pct = ((fund["target_val"] - price) / price) * 100.0
                    st.metric("Analisten Consensus Doel", f"{sym}{fund['target_val']:,.2f}", f"{up_pct:+.1f}% vs koers")

    # -----------------------------------------------------------------
    # TAB 4: PORTFOLIO RATING, TIMING-EERLIJKE BENCHMARK & WISHLIST
    # -----------------------------------------------------------------
    hist_eur_df_shared = pd.DataFrame()
    with tabs[3]:
        st.subheader("🏆 Portfolio Rating, Benchmark & Risicoprofiel")
        render_help_button(
            "Uitleg: Rating, Sharpe, Beta, DALBAR, SPIVA & 3-Staps Attributie",
            """
**1. Hoofd-benchmark: Standaard Vaste Wekelijkse ETF (Timing telt mee als skill)**
We vergelijken jouw resultaat met een passieve belegger die **exact hetzelfde totale netto bedrag** braaf elke week gelijkmatig in de gekozen ETF (bijv. WEBN of VWCE) stortte. Extra kopen in beursdips wordt zo terecht als **jouw verdienste** gerekend.

**2. De 3-Staps Performance Attributie**
* **Passieve Basis:** Wat een standaard wekelijkse ETF-inleg had opgeleverd.
* **+ Timing-Skill:** Extra euro's verdiend door juist in dips meer bij te storten.
* **+ Aandelenselectie:** Wat je losse aandelen extra (of minder) deden t.o.v. de ETF op dezelfde aankoopdata.

**3. Termen in lekentaal**
* **Sharpe / Sortino:** Hoeveel rendement je krijgt per eenheid schommeling (hoger = rustiger weg omhoog; wereldmarkt-gemiddelde is ca. 0,50). Sortino kijkt alleen naar dalingen.
* **Beta:** Hoe heftig je portefeuille meebeweegt met de markt (1,00 = gelijk aan de markt; onder 1,00 = iets rustiger).
* **DALBAR:** Amerikaans langlopend onderzoek waaruit blijkt dat de gemiddelde particuliere belegger ca. 3,5%/jr achterblijft op de markt door emotionele timing (kopen op pieken, verkopen in dips).
* **SPIVA:** Jaarlijkse scorekaart van S&P waaruit blijkt dat >85% van professionele actieve fondsen de index na kosten niet verslaat.
            """,
        )

        if transactions:
            bc1, bc2 = st.columns([1.2, 1.2])
            bm_scope_lbl = bc1.radio("Scope:", ["Volledige Portefeuille (incl. ETF's)", "Alleen Losse Aandelen (Stock Picking)"], horizontal=True)
            bm_choice = bc2.selectbox(
                "Vergelijk met Standaard Wekelijkse DCA in:",
                [("WEBN.DE", "Amundi Prime All-World (WEBN)"), ("VWCE.DE", "Vanguard FTSE All-World (VWCE)"), ("^GSPC", "S&P 500 (in hist. EUR)")],
                format_func=lambda x: x[1],
            )
            scope_code = "STOCKS_ONLY" if "Losse Aandelen" in bm_scope_lbl else "ALL"
            earliest_dt = min(t["date"] for t in transactions)
            start_str = max(earliest_dt - timedelta(days=5), date.today() - timedelta(days=365 * 5)).strftime("%Y-%m-%d")
            dl_tickers = tuple(sorted(set(all_tx_tickers) | {bm_choice[0]}))

            with st.spinner("Gevectoriseerde historie + historische FX & Rating berekenen..."):
                hist_eur_df_shared, _ = fetch_historical_prices_and_fx(dl_tickers, start_str)

            bm_res = compute_historical_performance_and_benchmark(
                transactions, hist_eur_df_shared, live_quotes=quotes, benchmark_ticker=bm_choice[0], scope=scope_code,
                risk_free_pct=float(settings.get("risk_free_rate_pct", 2.5)),
            )

            if bm_res:
                top_10 = [p["Ticker"] for p in positions[:10]]
                corr_df, clusters = compute_correlation_clusters(hist_eur_df_shared, top_10, threshold=0.72)

                rating = compute_portfolio_rating(
                    positions, bm_res, regions, sectors, clusters, acb["dca_monthly"],
                    target_etf_pct=float(settings["target_etf_pct"]),
                    max_cap_pct=float(settings["max_position_cap_pct"]),
                )
                r_col1, r_col2 = st.columns([1.0, 2.2])
                with r_col1:
                    rt_val = rating["total"]
                    rt_col = MATTE_COLORS["green"] if rt_val >= 7.2 else MATTE_COLORS["orange"] if rt_val >= 6.0 else MATTE_COLORS["red"]
                    st.markdown(
                        f'<div style="text-align:center; padding-top:8px;">'
                        f'<div class="score-badge" style="border:5px solid {rt_col}; color:{rt_col};">{rt_val}</div>'
                        f'<div style="font-size:1.2rem; color:#F59E0B; margin-top:6px;">{rating["stars"]}</div>'
                        f'<div style="font-weight:700; font-size:0.95rem;">{rating["verdict"]}</div>'
                        f'<div style="font-size:0.78rem; opacity:0.75;">Portfolio Rating / 10</div>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )
                with r_col2:
                    st.markdown("##### 📊 Opbouw Rapportcijfer (5 Pijlers)")
                    for p_lbl, p_sc in rating["pillars"].items():
                        st.progress(min(1.0, p_sc / 10.0), text=f"{p_lbl}: **{p_sc}/10**")

                with st.expander("🌍 Jouw Prestaties in Perspectief (Peers & Historische Benchmarks)", expanded=True):
                    st.dataframe(pd.DataFrame(rating["peers"]), use_container_width=True, hide_index=True)

                st.divider()
                st.markdown(f"##### ⚖️ Jouw Portefeuille vs. Standaard Wekelijkse {bm_choice[0]} (€ {bm_res['weekly_amt_eur']:,.0f}/week × {bm_res['n_weeks']} weken)")
                rk1, rk2, rk3, rk4 = st.columns(4)
                rk1.metric(
                    f"Jouw Rendement vs. Wekelijkse {bm_choice[0]}",
                    f"{bm_res['port_cum_pct']:+.2f}%",
                    delta=f"{bm_res['total_vs_const_pct']:+.2f}% vs vaste DCA ({bm_res['const_bm_cum_pct']:+.2f}%)",
                )
                rk2.metric(
                    "Voorsprong in Euro's (incl. netto div)",
                    f"€ {bm_res['total_vs_const_eur']:+,.0f}",
                    delta=f"{bm_res['xirr_vs_const_pct']:+.2f}%/jr XIRR" if bm_res["xirr_vs_const_pct"] is not None else None,
                )
                rk3.metric(
                    "Max Drawdown (vs. ETF)",
                    f"{bm_res['max_drawdown_pct']:.1f}%",
                    delta=f"ETF: {bm_res['bm_max_dd_pct']:.1f}% | Vol: {bm_res['volatility_pct']:.1f}%",
                    delta_color="off",
                )
                rk4.metric(
                    "Sharpe / Beta",
                    f"{bm_res['sharpe']:.2f} / {rating['w_beta']:.2f}",
                    delta=f"Sortino: {bm_res['sortino']:.2f}",
                    delta_color="off",
                )

                st.markdown("##### 🧩 3-Staps Performance Attributie (Waar komt jouw resultaat vandaan?)")
                a1, a2, a3, a4 = st.columns(4)
                a1.metric("1. Passieve Basis (Vaste DCA)", f"€ {bm_res['const_bm_final_eur']:,.0f}", f"{bm_res['const_bm_cum_pct']:+.2f}%", delta_color="off")
                a2.metric("2. + Jouw Timing-Skill", f"€ {bm_res['timing_eur']:+,.0f}", f"{bm_res['timing_pct']:+.2f}% door dip-inleg")
                a3.metric("3. + Aandelenselectie", f"€ {bm_res['selection_eur']:+,.0f}", f"{bm_res['selection_pct']:+.2f}% vs ETF op zelfde data")
                a4.metric("= Jouw Totaal (incl. div)", f"€ {bm_res['port_final_eur']:,.0f}", f"{bm_res['port_cum_pct']:+.2f}% (Brokerage € {bm_res['port_brokerage_eur']:,.0f})", delta_color="off")

                show_var_line = st.checkbox("Toon ook hulplijn 'ETF met jouw exacte dip-timing'", value=False)
                df_c = bm_res["df"]
                fig_bm = go.Figure()
                fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["Netto Inleg (€)"], name="Netto Eigen Inleg (€)", line=dict(color=MATTE_COLORS["grey"], width=1.8, dash="dot")))
                fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["Vaste Wekelijkse ETF (€)"], name=f"Standaard Wekelijkse {bm_choice[0]}", line=dict(color=MATTE_COLORS["orange"], width=2.4)))
                if show_var_line:
                    fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["ETF met Jouw Timing (€)"], name=f"{bm_choice[0]} met jouw dip-timing", line=dict(color=MATTE_COLORS["blue"], width=1.8, dash="dash")))
                fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["Jouw Portefeuille (€)"], name="Jouw Portefeuille (incl. Netto Div)", line=dict(color=MATTE_COLORS["green"], width=3.0)))
                fig_bm.update_layout(height=340, margin=dict(t=25, b=10, l=10, r=10), yaxis_title="Waarde (€)", hovermode="x unified", plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", legend=dict(orientation="h", y=1.08))
                fig_bm.update_xaxes(fixedrange=True)
                fig_bm.update_yaxes(fixedrange=True, gridcolor="rgba(128,128,128,0.15)")
                st.plotly_chart(fig_bm, use_container_width=True, config=PLOTLY_CONFIG, key="bm_chart")

                st.divider()
                st.markdown("##### 🥊 Direct Duel in Jouw Portefeuille: Eigen Losse Aandelen vs. Eigen ETF's")
                h2h = compute_stocks_vs_own_etfs(transactions, quotes, include_fees=include_fees)
                hw1, hw2, hw3 = st.columns(3)
                hw1.metric("Jouw Losse Aandelen (All-in)", f"{h2h['stocks_cum_pct']:+.2f}%", f"XIRR: {h2h['stocks_xirr']:+.2f}%/jr | +€ {h2h['stocks_gain_eur']:,.0f}" if h2h["stocks_xirr"] is not None else None, delta_color="off")
                hw2.metric("Jouw Eigen ETF's (WEBN + VWCE)", f"{h2h['etf_cum_pct']:+.2f}%", f"XIRR: {h2h['etf_xirr']:+.2f}%/jr | +€ {h2h['etf_gain_eur']:,.0f}" if h2h["etf_xirr"] is not None else None, delta_color="off")
                hw3.metric("Voorsprong Aandelen op Eigen ETF's", f"{h2h['cum_diff']:+.2f}%", f"{h2h['xirr_diff']:+.2f}% / jr (XIRR)" if h2h["xirr_diff"] is not None else None)

                if corr_df is not None:
                    st.divider()
                    cc1, cc2 = st.columns([1.6, 1.0])
                    with cc1:
                        st.markdown("##### 🔗 Correlatiematrix (Top 10 Posities, 1J in EUR)")
                        fig_cr = px.imshow(corr_df, text_auto=".2f", color_continuous_scale="RdBu_r", zmin=-1, zmax=1)
                        fig_cr.update_layout(height=360, margin=dict(t=15, b=10, l=5, r=5), paper_bgcolor="rgba(0,0,0,0)")
                        st.plotly_chart(fig_cr, use_container_width=True, config=PLOTLY_CONFIG, key="corr_hm")
                    with cc2:
                        st.markdown("##### ⚠️ Correlatie-Clusters (> 0,72)")
                        if clusters:
                            st.caption("Deze aandelen bewegen sterk samen — pas op voor schijnspreiding:")
                            st.dataframe(pd.DataFrame(clusters), use_container_width=True, hide_index=True)
                        else:
                            st.success("Geen sterk gecorreleerde clusters (> 0,72) in je top 10!")
        else:
            st.info("Importeer eerst transacties om je rating en benchmark door te rekenen.")

        st.divider()
        st.markdown("#### ❤️ Wishlist & Koopzone Bewaking")
        if wishlist:
            w_rows = []
            for w in wishlist:
                q = quotes.get(w["ticker"]) or {}
                lp = float(q.get("live_price", 0.0))
                tb = float(w.get("target_buy", 0.0))
                dist = ((lp - tb) / tb * 100.0) if (tb > 0 and lp > 0) else 0.0
                sig = "🟢 IN KOOPZONE" if (tb > 0 and lp > 0 and lp <= tb) else "🟠 BIJNA (<5%)" if (tb > 0 and lp > 0 and dist <= 5.0) else "⏳ Wachten"
                w_rows.append({
                    "Verwijder": False, "Ticker": w["ticker"], "Bedrijf": q.get("name", w["name"]),
                    "Valuta": q.get("currency", w["currency"]), "Koers": round(lp, 2),
                    "Koopdoel": round(tb, 2), "Afstand (%)": round(dist, 1), "Signaal": sig, "Notitie": w.get("notes", ""),
                })
            df_w = pd.DataFrame(w_rows)
            ed_w = st.data_editor(
                df_w,
                column_config={
                    "Verwijder": st.column_config.CheckboxColumn("🗑️", default=False),
                    "Ticker": st.column_config.TextColumn(disabled=True),
                    "Bedrijf": st.column_config.TextColumn(disabled=True),
                    "Valuta": st.column_config.TextColumn(disabled=True),
                    "Koers": st.column_config.NumberColumn(format="%.2f", disabled=True),
                    "Afstand (%)": st.column_config.NumberColumn(format="%+.1f%%", disabled=True),
                    "Signaal": st.column_config.TextColumn(disabled=True),
                },
                use_container_width=True, hide_index=True, key="wish_edit",
            )
            if not df_w[["Verwijder", "Koopdoel", "Notitie"]].equals(ed_w[["Verwijder", "Koopdoel", "Notitie"]]):
                new_wl = [
                    {"ticker": r["Ticker"], "name": r["Bedrijf"], "target_buy": float(r["Koopdoel"]), "currency": r["Valuta"], "notes": r["Notitie"]}
                    for _, r in ed_w.iterrows() if not r["Verwijder"]
                ]
                save_wishlist(new_wl)
                st.toast("Wishlist bijgewerkt!", icon="✅")
                st.rerun()
        else:
            st.caption("Je wishlist is leeg. Voeg aandelen toe via Tab 3 (Kwaliteit & Reverse-DCF).")

    # -----------------------------------------------------------------
    # TAB 5: TOEKOMSTBESTENDIGE BOX 3 (t/m 2028 & 2029+ WINSTBELASTING) & FIRE
    # -----------------------------------------------------------------
    with tabs[4]:
        st.subheader("🇳🇱 Box 3 Vermogensbelasting (Toekomstbestendig t/m 2032+) & FIRE")
        render_help_button(
            "Uitleg: Overbruggingswet (t/m 2028) vs. Vermogenswinstbelasting (2029+)",
            """
**1. Jaren t/m 2028 (Overbruggingswet: Forfaitair vs. Tegenbewijs)**
* **Forfaitair:** Belastingdienst rekent met forfaitaire percentages (2026: sparen 1,28%, beleggen 6,00%) mét **heffingsvrij vermogen** (€ 59.357 p.p. in 2026; dubbel met fiscaal partner).
* **Tegenbewijs (Werkelijk Rendement):** `(Eindwaarde − Beginwaarde − Netto stortingen) + Bruto Dividend + Spaarrente − Schuldrente`. Geen heffingsvrij vermogen (36% vanaf de eerste euro). Je kiest altijd het goedkoopste stelsel.

**2. Vanaf 2029 (Nieuwe Vermogenswinstbelasting — Realisatie)**
* **Geen belasting op ongerealiseerde koerswinst:** Koersstijging op aandelen en ETF's die je vasthoudt blijft **belastingvrij doorgroeien** (compounding) tot het moment dat je verkoopt.
* **Wel jaarlijks belast (boven heffingsvrij resultaat):** Direct rendement (bruto dividend + spaarrente − schuldrente) én **gerealiseerde verkoopwinst** bij verkoop (met fiscale step-up per 1 jan 2029).
* **Verliesverrekening:** Heb je in een jaar een netto verlies? Dat schuift door om toekomstige winsten mee te verrekenen.

**3. Toekomstbestendig**
De jaarkeuze groeit elk jaar automatisch mee en onder **⚙️ Tarieven & Vrijstellingen aanpassen** kun je na elke Prinsjesdag direct nieuwe percentages of vrijstellingen invullen zonder code aan te passen.
            """,
        )

        avail_years = get_available_tax_years(transactions)
        curr_year = date.today().year
        default_y_idx = avail_years.index(curr_year) if curr_year in avail_years else 0

        top_b1, top_b2 = st.columns([1.0, 1.5])
        b3_year = top_b1.selectbox(
            "Belastingjaar",
            avail_years,
            index=default_y_idx,
            format_func=lambda y: f"{y} ({'Winstbelasting' if y >= 2029 else 'Overbruggingswet'})",
        )
        has_partner = top_b2.checkbox("Fiscaal partner (verdubbelt vrijstelling & drempel)", value=True)

        yr_defaults = get_box3_year_defaults(b3_year)
        is_winst_regime = (yr_defaults["regime"] == "winstbelasting")
        yr_ledger = extract_year_ledger_summary(transactions, b3_year)

        custom_params = {}
        with st.expander(f"⚙️ Box 3 Tarieven & Vrijstellingen voor {b3_year} aanpassen (optioneel)"):
            st.caption("Pas deze cijfers aan zodra de Belastingdienst voor dit jaar definitieve tarieven publiceert.")
            if is_winst_regime:
                cp1, cp2 = st.columns(2)
                p_tar = cp1.number_input("Box 3 tarief (%)", 10.0, 55.0, float(yr_defaults["tarief"] * 100.0), 0.5, key=f"p_tar_{b3_year}")
                p_hvr = cp2.number_input("Heffingsvrij resultaat per persoon (€)", 0.0, 25000.0, float(yr_defaults["heffingsvrij_resultaat_pp"]), 100.0, key=f"p_hvr_{b3_year}")
                custom_params = {"tarief": p_tar / 100.0, "heffingsvrij_resultaat_pp": p_hvr}
            else:
                cp1, cp2, cp3, cp4, cp5 = st.columns(5)
                p_hvv = cp1.number_input("Heffingsvrij p.p. (€)", 0.0, 250000.0, float(yr_defaults["vrijstelling_pp"]), 500.0, key=f"p_hvv_{b3_year}")
                p_sp = cp2.number_input("Forfait sparen (%)", 0.0, 10.0, round(yr_defaults["forf_sparen"] * 100.0, 2), 0.05, key=f"p_sp_{b3_year}")
                p_bl = cp3.number_input("Forfait beleggen (%)", 0.0, 15.0, round(yr_defaults["forf_beleggen"] * 100.0, 2), 0.05, key=f"p_bl_{b3_year}")
                p_sc = cp4.number_input("Forfait schuld (%)", 0.0, 10.0, round(yr_defaults["forf_schuld"] * 100.0, 2), 0.05, key=f"p_sc_{b3_year}")
                p_tar = cp5.number_input("Tarief (%)", 10.0, 55.0, float(yr_defaults["tarief"] * 100.0), 0.5, key=f"p_tar_{b3_year}")
                custom_params = {
                    "vrijstelling_pp": p_hvv,
                    "forf_sparen": p_sp / 100.0,
                    "forf_beleggen": p_bl / 100.0,
                    "forf_schuld": p_sc / 100.0,
                    "tarief": p_tar / 100.0,
                }

        tr_spaar_jan1_auto = float((tr_cash_summary.get("jan1_balance_by_year") or {}).get(str(b3_year), 0.0))
        tr_rente_auto = float((tr_cash_summary.get("interest_by_year") or {}).get(str(b3_year), 0.0))

        # -------------------------------------------------------------
        # REGIME A: VANAF 2029 — NIEUWE VERMOGENSWINSTBELASTING
        # -------------------------------------------------------------
        if is_winst_regime:
            st.success(f"🏛️ **{yr_defaults['status_note']}**")
            st.caption(
                f"Uit je grootboek ({b3_year}): gerealiseerde verkoopwinst **€ {yr_ledger['realized_gain_eur']:+,.2f}**, "
                f"bruto dividend **€ {yr_ledger['dividends_gross_eur']:,.2f}**, TR-rente **€ {tr_rente_auto:,.2f}**. "
                f"(Voor toekomstige jaren kun je hieronder je verwachte cijfers simuleren.)"
            )

            w_c1, w_c2 = st.columns(2)
            with w_c1:
                st.markdown(f"##### 1. Direct Rendement in {b3_year} (Jaarlijks belast)")
                w_div = st.number_input(
                    f"Bruto Ontvangen Dividend in {b3_year} (€)", 0.0, 500_000.0,
                    float(yr_ledger["dividends_gross_eur"] if yr_ledger["dividends_gross_eur"] > 0 else round(acb["total_expected_div_eur"], 0)),
                    50.0, key=f"w_div_{b3_year}",
                )
                w_tr_r = st.number_input(
                    f"TR Spaarrente in {b3_year} (€)", 0.0, 100_000.0,
                    float(round(tr_rente_auto, 2)), 25.0, key=f"w_tr_r_{b3_year}",
                )
                w_ov_r = st.number_input(
                    "Overige Spaarrente buiten TR (€)", 0.0, 100_000.0, 0.0, 25.0, key=f"w_ov_r_{b3_year}",
                )
                w_sch_r = st.number_input(
                    "Betaalde Box 3 Schuldrente (aftrekbaar, €)", 0.0, 100_000.0, 0.0, 50.0, key=f"w_sch_r_{b3_year}",
                )

            with w_c2:
                st.markdown(f"##### 2. Vermogenswinst bij Verkoop in {b3_year}")
                w_real = st.number_input(
                    "Gerealiseerde Koerswinst / -verlies uit verkopen (€)", -1_000_000.0, 5_000_000.0,
                    float(yr_ledger["realized_gain_eur"]), 250.0, key=f"w_real_{b3_year}",
                    help="Alleen daadwerkelijk verkochte winst (boven gemiddelde verkrijgingsprijs / step-up 1-1-2029). € 0 als je niets verkoopt.",
                )
                w_verlies_prev = st.number_input(
                    "Verliesverrekening uit eerdere jaren (carry-forward, €)", 0.0, 1_000_000.0, 0.0, 250.0, key=f"w_loss_{b3_year}",
                )
                w_unreal = st.number_input(
                    f"Ongerealiseerde Koerswinst in {b3_year} (ONBELAST — alleen voor vergelijking, €)", -1_000_000.0, 5_000_000.0,
                    round(total_val * 0.07, 0) if b3_year > curr_year else 0.0, 500.0, key=f"w_unr_{b3_year}",
                    help="Deze koerswinst blijft onder de winstbelasting volledig onbelast zolang je niet verkoopt.",
                )

            wb = calculate_box3_winstbelasting(
                b3_year, has_partner,
                gerealiseerde_koerswinst=w_real,
                ontvangen_dividend=w_div,
                ontvangen_rente=(w_tr_r + w_ov_r),
                betaalde_schuldrente=w_sch_r,
                ongerealiseerde_koerswinst=w_unreal,
                verliesverrekening_voorgaand=w_verlies_prev,
                custom_params=custom_params,
            )

            st.caption(f"ℹ️ Heffingsvrij resultaat {b3_year}: **€ {wb['hvr_tot']:,.0f}** | Tarief: **{wb['tarief_pct']:.1f}%**")
            wm1, wm2, wm3, wm4 = st.columns(4)
            wm1.metric("Gerealiseerd Box 3 Inkomen", f"€ {wb['totaal_gerealiseerd_inkomen']:+,.2f}", f"Direct: € {wb['direct_rendement']:+,.0f} | Verkoop: € {wb['gerealiseerde_koerswinst']:+,.0f}", delta_color="off")
            wm2.metric("Belastbaar na Vrijstelling", f"€ {wb['belastbaar_resultaat']:,.2f}", f"Vrijstelling: € {wb['hvr_tot']:,.0f}", delta_color="off")
            wm3.metric(f"Te Betalen Box 3 ({b3_year})", f"€ {wb['tax_winstbelasting']:,.2f}", f"Carry-forward verlies: € {wb['nieuw_carryforward_verlies']:,.0f}" if wb["nieuw_carryforward_verlies"] > 0 else "Winstbelasting (Realisatie)", delta_color="off")
            wm4.metric("Uitgestelde Belasting vs. Aanwas", f"€ {wb['uitgestelde_belasting']:,.2f}", f"Oud aanwasplan was € {wb['tax_aanwas_ref']:,.0f}", delta_color="off")

        # -------------------------------------------------------------
        # REGIME B: t/m 2028 — OVERBRUGGINGSWET (FORFAITAIR vs TEGENBEWIJS)
        # -------------------------------------------------------------
        else:
            jan1_date = date(b3_year - 1, 12, 31)
            dec31_date = date(b3_year, 12, 31)

            val_jan1_est, n_pos_jan1, jan1_src = estimate_portfolio_value_on_date(transactions, jan1_date, hist_eur_df_shared)
            if b3_year >= curr_year:
                val_dec31_est = round(total_val, 2)
                dec31_src = "Actuele live marktwaarde"
            else:
                val_dec31_est, _, dec31_src = estimate_portfolio_value_on_date(transactions, dec31_date, hist_eur_df_shared)

            if tr_cash_summary.get("last_csv_date"):
                st.info(
                    f"📂 **Automatisch uit je Trade Republic CSV (`{tr_cash_summary['last_csv_date']}`):**  \n"
                    f"• **TR Beleggingen 1 jan {b3_year}:** € {val_jan1_est:,.2f} ({n_pos_jan1} posities via *{jan1_src}*)  \n"
                    f"• **TR Spaargeld 1 jan {b3_year}:** € {tr_spaar_jan1_auto:,.2f} | **TR Ontvangen Rente {b3_year}:** € {tr_rente_auto:,.2f}  \n"
                    f"• **Netto stortingen {b3_year}:** € {yr_ledger['net_deposits_eur']:,.2f} | **Bruto dividend {b3_year}:** € {yr_ledger['dividends_gross_eur']:,.2f} (bronbelasting € {yr_ledger['dividends_tax_eur']:,.2f})"
                )
            else:
                st.warning("💡 Upload links eenmalig je **Trade Republic CSV** om je TR-spaarsaldo op 1 januari en ontvangen TR-spaarrente automatisch in te vullen.")

            b_col1, b_col2 = st.columns(2)
            with b_col1:
                st.markdown(f"##### 1. Vermogen op Peildatum (1 januari {b3_year})")
                bel_jan1 = st.number_input(
                    f"Beleggingen 1 jan {b3_year} (€)", 0.0, 5_000_000.0, float(round(val_jan1_est, 2)), 500.0,
                    key=f"b3_bel_j1_{b3_year}",
                    help="Automatisch berekend uit je posities op 31-12 en historische slotkoersen. Je kunt het exacte bedrag van je TR jaaroverzicht invullen.",
                )
                tr_spaar_jan1 = st.number_input(
                    f"TR Spaargeld 1 jan {b3_year} (€)", 0.0, 5_000_000.0, float(round(tr_spaar_jan1_auto, 2)), 250.0,
                    key=f"b3_tr_sp_{b3_year}",
                )
                overig_spaar_jan1 = st.number_input(
                    f"Overig Spaargeld buiten TR op 1 jan {b3_year} (€)", 0.0, 5_000_000.0, 0.0, 500.0,
                    key=f"b3_ov_sp_{b3_year}",
                    help="Bijv. betaal- en spaarrekeningen bij andere banken van jou en je partner samen.",
                )
                schuld_jan1 = st.number_input(
                    f"Box 3 Schulden 1 jan {b3_year} (€)", 0.0, 5_000_000.0, 0.0, 500.0,
                    key=f"b3_sch_{b3_year}",
                )

            with b_col2:
                st.markdown(f"##### 2. Werkelijk Rendement in {b3_year} (Tegenbewijs)")
                bel_dec31 = st.number_input(
                    f"Beleggingen 31 dec / Huidig {b3_year} (€)", 0.0, 5_000_000.0, float(round(val_dec31_est, 2)), 500.0,
                    key=f"b3_bel_d31_{b3_year}",
                    help=f"Bron: {dec31_src}",
                )
                net_stort = st.number_input(
                    f"Netto Stortingen in {b3_year} (Koop − Verkoop, €)", -1_000_000.0, 1_000_000.0, float(yr_ledger["net_deposits_eur"]), 250.0,
                    key=f"b3_nst_{b3_year}",
                )
                ontv_div = st.number_input(
                    f"Bruto Ontvangen Dividend in {b3_year} (€)", 0.0, 500_000.0, float(yr_ledger["dividends_gross_eur"]), 50.0,
                    key=f"b3_div_{b3_year}",
                )
                r_c1, r_c2 = st.columns(2)
                tr_rente = r_c1.number_input(
                    f"TR Spaarrente {b3_year} (€)", 0.0, 100_000.0, float(round(tr_rente_auto, 2)), 25.0,
                    key=f"b3_tr_r_{b3_year}",
                )
                overig_rente = r_c2.number_input(
                    "Overige Rente buiten TR (€)", 0.0, 100_000.0, 0.0, 25.0,
                    key=f"b3_ov_r_{b3_year}",
                )

            b3 = calculate_box3_comparison(
                b3_year, has_partner, bel_jan1, (tr_spaar_jan1 + overig_spaar_jan1), schuld_jan1,
                bel_dec31, net_stort, ontv_div, (tr_rente + overig_rente), custom_params=custom_params,
            )

            st.caption(f"ℹ️ {b3['status_note']} | Heffingsvrij vermogen: **€ {b3['vrijstelling_tot']:,.0f}**")
            for w_msg in b3["warnings"]:
                st.warning(f"⚠️ {w_msg}")

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Forfaitaire Belasting", f"€ {b3['tax_forfaitair']:,.2f}", f"Grondslag: € {b3['grondslag']:,.0f} ({b3['tot_forf_pct']:.2f}% forf.)", delta_color="off")
            m2.metric("Werkelijk Rendement", f"€ {b3['werkelijk_rendement']:+,.2f}", f"Koerswinst: € {b3['koerswinst_beleggingen']:+,.0f} | Beleg.: {b3['bel_real_pct']:+.1f}%", delta_color="off")
            m3.metric("Tegenbewijs Belasting", f"€ {b3['tax_werkelijk']:,.2f}", "Geen heffingsvrij vermogen", delta_color="off")
            m4.metric("Laagste Belasting", f"€ {b3['optimal_tax']:,.2f}", f"Kies: {b3['best_regime']} (Bespaar € {b3['besparing']:,.0f})", delta_color="off")

        # -------------------------------------------------------------
        # FIRE & VERVROEGD PENSIOEN SIMULATOR (2029+ WINSTBELASTING)
        # -------------------------------------------------------------
        st.divider()
        st.subheader("🚀 FIRE & Vervroegd Pensioen Simulator (incl. 2029+ Vermogenswinstbelasting)")
        render_help_button(
            "Uitleg: Hoe werkt de 2029+ Vermogenswinstbelasting in deze FIRE-grafiek?",
            """
* **T/m 2028:** Overbruggingswet (forfaitair). Per **1 januari 2029** vindt een fiscale *step-up* plaats (kostprijs = marktwaarde op 1-1-2029).
* **Vanaf 2029 (Winstbelasting):** Alleen je jaarlijkse **dividend** en eventuele **tussentijdse verkopen (herbalancering)** worden jaarlijks belast boven het heffingsvrije resultaat (€ 1.800 p.p. / € 3.600 met partner). De ongerealiseerde koersgroei blijft **bruto door-compounden**.
* **Portefeuille vs. Netto na latente claim:** De blauwe hoofdlijn is je groeiende portefeuillewaarde. De gestippelde lijn daaronder toont wat je overhoudt als je op die dag in één keer alles zou verkopen en 36% winstbelasting over de opgebouwde koerswinst zou afrekenen.
* **Echte Netto 4%-Opname:** Als je met vervroegd pensioen gaat en jaarlijks 4% opneemt, betaal je alléén 36% belasting over het **winstdeel** van die 4% (minus je jaarlijkse heffingsvrije resultaat) — je eigen inleg blijft belastingvrij.
            """,
        )

        fc1, fc2 = st.columns([1.05, 1.95])
        with fc1:
            f_age = st.number_input("Huidige leeftijd", 18, 70, 37, 1)
            f_cap = st.number_input("Startkapitaal (€)", 0.0, 5_000_000.0, round(total_val + cash_eur, 0), 1000.0)
            f_mnd = st.number_input("Maandelijkse inleg (€)", 0.0, 25000.0, round(float(settings["weekly_dca_eur"]) * 4.33, 0), 50.0)
            f_yrs = st.slider("Horizon (jaren)", 5, 35, 20)
            f_roi = st.slider("Verwacht bruto totaalrendement (%/jr)", 3.0, 13.0, 8.0, 0.5)
            f_div_y = st.slider("Waarvan direct dividendrendement (%/jr)", 0.0, 5.0, round(min(5.0, max(0.0, yield_pct_port)), 1), 0.1)
            f_turn = st.slider("Jaarlijkse verkoop / herbalancering (%)", 0, 50, 5, 5, help="0% = puur buy & hold (accumulerende ETF); 5-10% = licht herbalanceren/trimmen.")
            f_fire_mnd = st.number_input("Gewenst netto inkomen p/m (4%-regel, €)", 500.0, 15000.0, 5000.0, 250.0)
            show_old_aanwas = st.checkbox("Toon verworpen 2029+ Aanwasstelsel ter vergelijking", value=True)

        with fc2:
            df_fire = simulate_fire_with_tax_drag(
                start_capital=f_cap,
                monthly_deposit=f_mnd,
                current_age=int(f_age),
                years=int(f_yrs),
                expected_return_pct=f_roi,
                dividend_yield_pct=f_div_y,
                annual_turnover_pct=float(f_turn),
                has_partner=has_partner,
            )
            fire_target = f_fire_mnd * 12 * 25
            fig_f = go.Figure()
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["Eigen Inleg (€)"], name="Eigen Inleg", line=dict(color=MATTE_COLORS["grey"], width=2, dash="dot")))
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["Bruto (Zonder Box 3)"], name="Bruto (Zonder Box 3)", line=dict(color=MATTE_COLORS["green"], width=2.2, dash="dash")))
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["2029+ Winstbelasting (Portefeuille)"], name="NL Pad: 2029+ Winstbelasting (Portefeuille)", line=dict(color=MATTE_COLORS["blue"], width=3.2)))
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["2029+ Winstbelasting (Netto na claim)"], name="2029+ Winstbelasting (Netto na latente claim)", line=dict(color="#06B6D4", width=2.2, dash="dot")))
            if show_old_aanwas:
                fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["Verworpen: 2029+ Aanwas"], name="Verworpen: 2029+ Aanwas (36%)", line=dict(color=MATTE_COLORS["orange"], width=2.0, dash="dashdot")))

            fig_f.add_hline(y=fire_target, line_dash="dot", line_color=MATTE_COLORS["red"], annotation_text=f"FIRE Doel: € {fire_target:,.0f}")
            fig_f.update_layout(
                height=390, margin=dict(t=40, b=15, l=10, r=10),
                xaxis_title="Leeftijd", yaxis_title="Vermogen (€)", hovermode="x unified",
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                legend=dict(orientation="h", y=1.12),
            )
            fig_f.update_xaxes(fixedrange=True)
            fig_f.update_yaxes(fixedrange=True, gridcolor="rgba(128,128,128,0.15)")
            st.plotly_chart(fig_f, use_container_width=True, config=PLOTLY_CONFIG, key="fire_tax_chart")

            last_r = df_fire.iloc[-1]
            voordeel_vs_aanwas_port = float(last_r["2029+ Winstbelasting (Portefeuille)"] - last_r["Verworpen: 2029+ Aanwas"])
            voordeel_vs_aanwas_netto = float(last_r["2029+ Winstbelasting (Netto na claim)"] - last_r["Verworpen: 2029+ Aanwas"])
            st.success(
                f"🎉 **Op leeftijd {int(last_r['Leeftijd'])} onder 2029+ Vermogenswinstbelasting:**  \n"
                f"• **Portefeuillewaarde:** € {last_r['2029+ Winstbelasting (Portefeuille)']:,.0f} (latente claim bij directe volledige verkoop: € {last_r['Latente Claim (€)']:,.0f} → netto **€ {last_r['2029+ Winstbelasting (Netto na claim)']:,.0f}**).  \n"
                f"• **Echte netto 4%-opname:** **€ {last_r['Netto 4% Opname (€/mnd)']:,.0f} / maand** (belast alleen over het winstdeel boven je jaarlijkse vrijstelling).  \n"
                f"• **Winst t.o.v. het verworpen aanwasstelsel:** **€ {voordeel_vs_aanwas_port:+,.0f}** meer vermogen aan het werk (**€ {voordeel_vs_aanwas_netto:+,.0f}** zelfs na directe volledige afrekening van de latente claim)."
            )


if st.session_state.get("authentication_status") is False:
    st.error("Gebruikersnaam of wachtwoord is onjuist.")
elif st.session_state.get("authentication_status") is None:
    st.warning("Voer je inloggegevens in om Aandelen Cockpit Pro te openen.")
elif st.session_state.get("authentication_status"):
    render_dashboard()
