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
    load_transactions,
    load_wishlist,
    parse_tr_csv,
    remap_ticker_in_transactions,
    save_custom_isin_map,
    save_settings,
    save_thesis,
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
    compute_quality_scorecard,
    compute_reverse_dcf,
    compute_sensitivity_matrix,
    compute_xirr,
)
from tax_fire import (
    calculate_box3_comparison,
    extract_year_ledger_summary,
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
            width: 84px; height: 84px; border-radius: 50%;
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
    """Compacte mobielvriendelijke uitlegknop in lekentaal."""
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

    if "search_results" not in st.session_state:
        st.session_state["search_results"] = []

    # =================================================================
    # SIDEBAR: BELEID, TRADE REPUBLIC IMPORT & BACKUP
    # =================================================================
    st.sidebar.markdown(f"### 👤 {st.session_state.get('name', auth_name)}")
    authenticator.logout("Uitloggen", "sidebar")
    st.sidebar.divider()

    with st.sidebar.expander("🎯 Portefeuillebeleid & Cash", expanded=False):
        with st.form("policy_form"):
            s_cash = st.number_input("Vrije Cash / Spaarbuffer (€)", 0.0, 1_000_000.0, float(settings["cash_eur"]), 100.0)
            s_etf = st.slider("Doelweging Core All-World ETF (%)", 0, 100, int(settings["target_etf_pct"]))
            s_cap = st.slider("Max Cap per los aandeel (%)", 3, 30, int(settings["max_position_cap_pct"]))
            s_dca = st.number_input("Standaard Wekelijkse DCA (€)", 0.0, 10000.0, float(settings["weekly_dca_eur"]), 25.0)
            s_fees = st.checkbox("Transactiekosten meerekenen in Buy-in", value=bool(settings.get("include_fees_in_cost", True)))
            if st.form_submit_button("💾 Beleid Opslaan", use_container_width=True):
                settings.update({
                    "cash_eur": s_cash,
                    "target_etf_pct": float(s_etf),
                    "max_position_cap_pct": float(s_cap),
                    "weekly_dca_eur": s_dca,
                    "include_fees_in_cost": s_fees,
                })
                save_settings(settings)
                st.toast("Beleid opgeslagen!", icon="✅")
                st.rerun()

    st.sidebar.markdown("#### 📂 Trade Republic CSV Import")
    up_csv = st.sidebar.file_uploader("Upload Trade Republic CSV", type=["csv"])
    replace_csv = st.sidebar.checkbox(
        "Vervang oude transacties volledig",
        value=False,
        help="Uit = slimme merge (voegt alleen nieuwe transacties toe en bewaart handmatige items).",
    )
    if up_csv and st.sidebar.button("📥 Verwerk CSV", type="primary", use_container_width=True):
        try:
            parsed_txs, unmapped = parse_tr_csv(up_csv)
            added, skipped = upsert_transactions(parsed_txs, replace_all=replace_csv)
            st.sidebar.success(f"{added} nieuwe transacties verwerkt ({skipped} duplicaten overgeslagen).")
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

    quotes = {}
    if all_quote_tickers:
        with st.spinner("⚡ Live koersen & EUR-wisselkoersen ophalen..."):
            quotes = fetch_batch_quotes(all_quote_tickers)

    acb = compute_acb_positions(transactions, quotes, include_fees=bool(settings.get("include_fees_in_cost", True)))
    positions = acb["positions"]
    total_val = acb["total_val_eur"]
    cash_eur = float(settings.get("cash_eur", 0.0))
    xirr_pct = compute_xirr(transactions, total_val, include_fees=bool(settings.get("include_fees_in_cost", True)))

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

    # =================================================================
    # 5 VLAKKE HOOFDTABS
    # =================================================================
    tabs = st.tabs([
        "🎯 Cockpit & DCA",
        "📋 Posities & TR-Check",
        "🔬 Kwaliteit & Reverse-DCF",
        "⚡ Risico, Benchmark & Wishlist",
        "🇳🇱 Box 3 & FIRE",
    ])

    # -----------------------------------------------------------------
    # TAB 1: COCKPIT & WEKELIJKSE DCA-ASSISTENT
    # -----------------------------------------------------------------
    with tabs[0]:
        if acb["missing_price_tickers"]:
            st.error(
                f"⚠️ **Waardeverschil met Trade Republic gedetecteerd:** Voor deze posities kon Yahoo geen koers ophalen (ze staan nu op € 0): "
                f"**{', '.join(acb['missing_price_tickers'])}**. Koppel ze in Tab *Posities & TR-Check → ISIN Koppeling*."
            )

        if not positions:
            st.info("👋 Upload links je **Trade Republic CSV** (of een **JSON-backup**) om direct je portefeuille, TR-reconciliatie en DCA-plan te zien.")
        else:
            render_help_button(
                "Uitleg: waar kijk ik naar? (En waarom verschilt het % soms van TR?)",
                """
**Zo lees je de 4 kaarten in gewone taal:**
* **Belegd Vermogen (EUR):** De actuele waarde van al je openstaande aandelen en ETF's samen. *Netto Inleg* is het bedrag dat netto vanaf je bankrekening in je portefeuille zit (alle aankopen minus verkopen).
* **Totaal Rendement (TR Max-stijl):** Alle winst die je ooit hebt gemaakt — dus je openstaande koerswinst **plús** je eerder verzilverde verkoopwinsten **plús** al je ontvangen dividenden. Het **cumulatieve %** sluit daarom het best aan op de **Max**-stand in de Trade Republic app.
* **XIRR (% per jaar):** Je echte *gemiddelde rendement per jaar*. Handig omdat je wekelijks/maandelijks bijstort: geld dat 2 jaar geleden is ingelegd telt zwaarder mee dan geld van vorige week. Omdat je langer dan 1 jaar belegt, is dit jaargemiddelde logischerwijs lager dan het cumulatieve *Max*-percentage in TR.
* **Ongerealiseerde Koerswinst (excl. div):** Alleen de winst op de stukken die je *nu nog in handen hebt* t.o.v. je gemiddelde aankoopprijs (Buy-in). Dit sluit aan op het percentage dat TR bij losse posities toont.
* **Verwacht Dividend / Jaar:** Schatting van je dividend de komende 12 maanden. **Yield** = t.o.v. de koers van vandaag. **YoC (Yield on Cost)** = t.o.v. wat jij er ooit voor betaald hebt.

**Blijft er toch ~1% waardeverschil met Trade Republic?**
1. Trade Republic rekent live via Lang & Schwarz (Duitsland) in EUR, terwijl Yahoo Finance op US-aandelen soms 15 min achterloopt of een iets andere EUR/USD-koers pakt.
2. Recente aankopen of Saveback die ná je laatste CSV-export zijn gedaan zitten nog niet in de app.
                """,
            )

            tr_unr_pct = (acb["total_unrealized_eur"] / acb["total_open_cost_eur"] * 100.0) if acb["total_open_cost_eur"] > 0 else 0.0
            yield_pct = (acb["total_expected_div_eur"] / total_val * 100.0) if total_val > 0 else 0.0
            yoc_pct = (acb["total_expected_div_eur"] / acb["total_open_cost_eur"] * 100.0) if acb["total_open_cost_eur"] > 0 else 0.0

            k1, k2, k3, k4 = st.columns(4)
            k1.metric(
                "Belegd Vermogen (EUR)",
                f"€ {total_val:,.2f}",
                delta=f"Netto inleg: € {acb['total_net_invested_eur']:,.2f}" if cash_eur <= 0 else f"Incl. cash: € {total_val + cash_eur:,.0f}",
                delta_color="off",
                help="Actuele marktwaarde van al je openstaande posities omgerekend naar euro's.",
            )
            k2.metric(
                "Totaal Rendement (TR Max-stijl)",
                f"€ {acb['total_wealth_gain_eur']:+,.2f}",
                delta=f"{acb['total_cum_return_pct']:+.2f}% cumulatief" + (f" | XIRR {xirr_pct:+.1f}%/jr" if xirr_pct is not None else ""),
                help="Alle winst samen: openstaande koerswinst + gerealiseerde verkoopwinst + ontvangen dividend, gedeeld door je netto eigen inleg.",
            )
            k3.metric(
                "Ongerealiseerde Koerswinst",
                f"€ {acb['total_unrealized_eur']:+,.2f}",
                delta=f"{tr_unr_pct:+.2f}% op Buy-in (excl. div)",
                help="Alleen het koersverschil op je huidige openstaande aandelen t.o.v. je gemiddelde aankoopprijs (Buy-in).",
            )
            k4.metric(
                "Verwacht Dividend / Jaar",
                f"€ {acb['total_expected_div_eur']:,.2f}",
                delta=f"Yield {yield_pct:.2f}% | YoC {yoc_pct:.2f}%",
                delta_color="off",
                help="Verwacht jaarlijks dividend op basis van uitkeringen in de afgelopen 12 maanden.",
            )

            st.divider()
            dca_l, dca_r = st.columns([1.2, 1.8])
            with dca_l:
                st.markdown("#### 🧭 Wekelijkse DCA- & Cap-Assistent")
                render_help_button(
                    "Hoe werkt de DCA-Assistent?",
                    """
Vul het bedrag in dat je deze week of maand wilt beleggen. De assistent houdt je automatisch aan je eigen spelregels (in te stellen in het zijmenu):
* **Core ETF-doel (bijv. 25%):** Is je All-World ETF onder je doel gezakt, dan adviseert de app om eerst een deel van je inleg in de ETF te stoppen.
* **Max Cap (bijv. 10%):** Groeit een los aandeel boven je limiet, dan krijg je een waarschuwing zodat je daar even niet bijstort (of een stukje winst kunt afromen).
* **Kandidaten rechts:** Posities met de laagste weging die nog volop ruimte hebben tot je cap, plus wishlist-aandelen die in je koopzone staan.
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
Een All-World ETF bestaat voor ~62% uit Amerikaanse bedrijven en ~25% uit Tech. Normale apps zetten je ETF op één hoop ("Wereldwijd"), waardoor je werkelijke risico verborgen blijft.
**Look-Through** kijkt *door* je ETF heen en telt de onderliggende VS-, Tech- en Dollar-weging op bij je losse aandelen. Zo zie je hoe sterk je écht afhankelijk bent van bijvoorbeeld de VS of de dollar.
                """,
            )
            regions, sectors, currencies = compute_lookthrough_allocations(positions)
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
                hm_mode = st.radio("Treemap kleur:", ["TR Winst (%)", "Dag %"], horizontal=True)
                df_tm = pd.DataFrame(positions)
                bound = 3.5 if hm_mode == "Dag %" else 35.0
                fig_tm = px.treemap(
                    df_tm, path=[px.Constant("Portfolio"), "Type", "Ticker"], values="Waarde (€)", color=hm_mode,
                    color_continuous_scale=["#EF4444", "#334155", "#10B981"], color_continuous_midpoint=0, range_color=[-bound, bound],
                    hover_data={"Naam": True, "Waarde (€)": ":,.2f", "TR Koerswinst (€)": ":+,.2f", "TR Winst (%)": ":+.1f"},
                )
                fig_tm.update_traces(textinfo="label+percent parent", textfont=dict(size=13, color="white"))
                fig_tm.update_layout(height=340, margin=dict(t=10, b=10, l=0, r=0), paper_bgcolor="rgba(0,0,0,0)")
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
* **Buy-in (€):** Je gemiddelde aankoopprijs per stuk (Average Cost Basis) — precies hoe Trade Republic hem berekent.
* **Open Inleg (€):** `Aantal × Buy-in`. Wat je huidige stukken je gemiddeld hebben gekost.
* **TR Koerswinst (€) & %:** `Waarde − Open Inleg`. Dit is het getal dat Trade Republic bij elke losse positie laat zien.
* **Gerealiseerd (€):** Winst of verlies op aandelen die je eerder al (deels) verkocht hebt.
* **Ontv. Div (€):** Al het dividend dat je op dit aandeel ontvangen hebt.
* **Thesis Journal:** Schrijf op een rustig moment op *waarom* je een aandeel bezit en wanneer je verkoopt. Dat voorkomt emotionele beslissingen als een koers plots 15% zakt.
            """,
        )

        if positions:
            r1, r2, r3, r4 = st.columns(4)
            r1.metric("TR Openstaande Inleg", f"€ {acb['total_open_cost_eur']:,.2f}", f"Netto bank-inleg: € {acb['total_net_invested_eur']:,.2f}", delta_color="off")
            r2.metric("TR Ongerealiseerde Winst", f"€ {acb['total_unrealized_eur']:+,.2f}", f"{(acb['total_unrealized_eur']/acb['total_open_cost_eur']*100 if acb['total_open_cost_eur'] else 0):+.2f}% op Buy-in")
            r3.metric("Gerealiseerde Winst", f"€ {acb['total_realized_eur']:+,.2f}", f"Waarvan gesloten: € {acb['closed_realized_eur']:+,.0f}", delta_color="off")
            r4.metric("Totaal Ontvangen Dividend", f"€ {acb['total_dividends_eur']:,.2f}", f"Totaal Max %: {acb['total_cum_return_pct']:+.2f}%", delta_color="off")

            with st.expander("🔍 TR-Verschilcheck: vergelijk direct met je Trade Republic app"):
                tr_app_val = st.number_input("Vul huidige Brokerage-waarde uit je TR-app in (€)", 0.0, 5_000_000.0, round(total_val, 2), 100.0)
                diff_tr = tr_app_val - total_val
                st.write(
                    f"**Verschil (TR minus deze app):** `€ {diff_tr:+,.2f}` ({(diff_tr / tr_app_val * 100 if tr_app_val > 0 else 0):+.2f}%).  \n"
                    f"Als dit verschil groter is dan ~0,5%, check dan in de tabel hieronder of er een positie op **Koers € 0,00** staat, "
                    f"of upload een verse Trade Republic CSV voor recente aankopen/Saveback."
                )

            df_pos = pd.DataFrame(positions)
            st.dataframe(
                df_pos[[
                    "Ticker", "Naam", "Type", "Aantal", "Buy-in (€)", "Open Inleg (€)",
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
                mt_ticker = st.text_input("Ticker (bijv. ASML.AS, MSFT, VWCE.DE)").strip().upper()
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

        with st.expander("🔧 ISIN → Yahoo Ticker Koppeling (voor EUR/Xetra koersen of nieuwe ISIN's)"):
            st.caption(
                "Wil je voor een US-aandeel liever de Europese Xetra EUR-notering volgen (bijv. `MSF.DE` i.p.v. `MSFT`) "
                "of een nieuwe Trade Republic ISIN koppelen? Pas het hier aan — Finviz & fundamentals blijven automatisch werken."
            )
            mc1, mc2, mc3 = st.columns([1.4, 1.4, 0.8])
            map_isin = mc1.text_input("ISIN of huidige ticker", placeholder="Bijv. US5949181045 of MSFT")
            map_yf = mc2.text_input("Nieuwe Yahoo Ticker", placeholder="Bijv. MSF.DE of NVDA")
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
                df_tx = pd.DataFrame(transactions)[["id", "tx_date", "ticker", "isin", "tx_type", "shares", "amount_eur", "fee_eur", "source"]].sort_values("tx_date", ascending=False)
                st.dataframe(df_tx, use_container_width=True, hide_index=True)
                del_id = st.number_input("Verwijder transactie op ID", min_value=0, step=1, value=0)
                if del_id > 0 and st.button("🗑️ Verwijder ID"):
                    delete_transaction(int(del_id))
                    st.rerun()

    # -----------------------------------------------------------------
    # TAB 3: KWALITEIT (4 PIJLERS) & REVERSE-DCF ANALYSE
    # -----------------------------------------------------------------
    with tabs[2]:
        st.subheader("🔬 Kwaliteitsanalyse & Reverse-DCF Waardering")
        render_help_button(
            "Uitleg: Quality Score, Reverse-DCF & alle ratio's in lekentaal",
            """
**1. De 4-Pijler Quality Score (0–10)**
* **Winstgevendheid & Moat:** Hoe goed een bedrijf geld verdient met elke geïnvesteerde euro (**ROIC** > 15% = top) en hoeveel echte cash er overblijft (**FCF-marge**).
* **Balans & Veiligheid:** **Net Debt / EBITDA** laat zien in hoeveel jaar het bedrijf zijn schuld kan aflossen (onder 1,5× is ijzersterk; negatief betekent meer cash dan schuld). **Interest Coverage** toont hoe vaak de rente uit de winst betaald kan worden.
* **Groei:** Gemiddelde jaarlijkse groei van omzet en vrije kasstroom (FCF) over de laatste 3 jaar.
* **Waardering:** **FCF Yield** is de vrije kasstroom gedeeld door de beurswaarde (vergelijk het met een "spaarrente" van het bedrijf — boven 4% is vaak aantrekkelijk). **Forward P/E** is hoeveel keer de verwachte jaarwinst je betaalt.

**2. Wat is een Reverse-DCF?**
In plaats van gokken wat een aandeel waard is, draaien we het om: *hoe hard moet de vrije kasstroom de komende 10 jaar groeien om de huidige beurskoers waar te maken (bijv. om 10% rendement per jaar te halen)?*
* Prijs de markt **6% groei** in, terwijl het bedrijf al jaren **14% groeit**? Dan is het aandeel waarschijnlijk aantrekkelijk geprijsd.
* Prijs de markt **25% groei** in? Dan is het aandeel geprijsd voor perfectie en is er weinig foutmarge.

**3. Grafiek (SMA 50/200 & RSI)**
* **SMA 50 / SMA 200:** Gemiddelde koers van de laatste 50 en 200 beursdagen (geeft de trend aan).
* **RSI (14):** Boven **70** = koers is heel snel gestegen (mogelijk even oververhit). Onder **30** = koers is hard gedaald (mogelijke dip/koopkans).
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

            with st.spinner(f"4-laags fundamentals (Yahoo + Jaarrekening + Finviz) laden voor {sel_ticker}..."):
                fund = fetch_fundamentals(sel_ticker)

            info = fund["info"]
            curr = info.get("currency", "USD")
            price = float(info.get("currentPrice", 0.0))
            sym = "€" if curr == "EUR" else "$" if curr == "USD" else f"{curr} "
            eur_conv = get_currency_rate(curr, "EUR")
            scorecard = compute_quality_scorecard(fund)
            comp_name = info.get("longName") or info.get("shortName") or sel_ticker

            st.divider()
            h1, h2, h3 = st.columns([2.2, 1.1, 1.5])
            with h1:
                st.markdown(f"### {comp_name} ({sel_ticker})")
                st.caption(f"🏭 {info.get('sector')}  •  🌍 {info.get('country')}  •  💱 {curr}")
                st.markdown(f"#### {sym}{price:,.2f}  *(≈ € {price * eur_conv:,.2f})*")
                lo52, hi52 = info.get("fiftyTwoWeekLow"), info.get("fiftyTwoWeekHigh")
                if lo52 and hi52 and hi52 > lo52 and price > 0:
                    pos52 = max(0.0, min(1.0, (price - lo52) / (hi52 - lo52)))
                    st.progress(pos52, text=f"52W Range: {sym}{lo52:,.2f} — {sym}{hi52:,.2f} ({pos52*100:.0f}%)")

            with h2:
                sc_tot = scorecard["total"]
                sc_col = MATTE_COLORS["green"] if sc_tot >= 7.2 else MATTE_COLORS["orange"] if sc_tot >= 5.5 else MATTE_COLORS["red"]
                st.markdown(
                    f'<div style="text-align:center;"><div class="score-badge" style="border:5px solid {sc_col}; color:{sc_col};">{sc_tot}</div>'
                    f'<div style="font-size:0.80rem; margin-top:6px; opacity:0.85;">Quality Score / 10</div></div>',
                    unsafe_allow_html=True,
                )

            with h3:
                for p_lbl, p_sc in scorecard["pillars"].items():
                    st.progress(min(1.0, p_sc / 10.0), text=f"{p_lbl}: **{p_sc}/10**")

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
            mcap, fcf_0 = fund.get("market_cap"), fund.get("fcf_latest")
            if mcap and fcf_0 and fcf_0 > 0:
                rc1, rc2, rc3, rc4 = st.columns([1.1, 1.1, 1.1, 1.5])
                disc_r = rc1.slider("Vereist Rendement (%/jr)", 7.0, 15.0, 10.0, 0.5)
                term_m = rc2.slider("Exit Multiple (na 10j)", 10.0, 30.0, 18.0, 1.0)
                implied_g = compute_reverse_dcf(mcap, fcf_0, discount_rate_pct=disc_r, terminal_multiple=term_m, years=10)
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

                sens_df = compute_sensitivity_matrix(mcap, fcf_0, years=10)
                if sens_df is not None:
                    with st.expander("📊 Sensitivity Matrix (Vereist Rendement vs. Exit Multiple)"):
                        st.dataframe(sens_df, use_container_width=True, hide_index=True)
            else:
                st.info("Reverse-DCF niet mogelijk: positieve Free Cash Flow of Market Cap ontbreekt (bijv. bij ETF's, banken of verlieslatende bedrijven).")

            st.divider()
            st.markdown("#### 📊 Fundamentele Kerncijfers (incl. Bronvermelding)")
            m = fund["metrics"]
            specs = [
                ("ROIC", "roic", "{:.1f}%", "Rendement op geïnvesteerd kapitaal. Boven 15% duidt op een sterk concurrentievoordeel."),
                ("FCF Marge", "fcf_margin", "{:.1f}%", "Percentage van de omzet dat overblijft als vrije cash. Boven 15% is erg sterk."),
                ("FCF Yield", "fcf_yield", "{:.2f}%", "Vrije kasstroom gedeeld door beurswaarde. Hoger = goedkoper gewaardeerd."),
                ("Net Debt / EBITDA", "net_debt_ebitda", "{:.2f}x", "Aantal jaar winst nodig om netto schuld af te lossen. Onder 1,5x is gezond; negatief = netto cash."),
                ("Interest Coverage", "interest_coverage", "{:.1f}x", "Hoe vaak de rente uit de operationele winst betaald kan worden. Boven 6x is veilig."),
                ("Forward P/E", "forward_pe", "{:.1f}x", "Koers gedeeld door de verwachte winst van komend jaar."),
                ("Trailing P/E", "pe", "{:.1f}x", "Koers gedeeld door de behaalde winst van de afgelopen 12 maanden."),
                ("ROE", "roe", "{:.1f}%", "Rendement op eigen vermogen. Boven 15% is sterk."),
                ("Netto Winstmarge", "margin", "{:.1f}%", "Hoeveel cent nettowinst er overblijft van elke euro omzet."),
                ("Debt / Equity", "de", "{:.2f}", "Verhouding schuld t.o.v. eigen vermogen."),
                ("Current Ratio", "cr", "{:.2f}", "Korte-termijn bezittingen gedeeld door korte-termijn schulden. Boven 1,5 is ruim."),
                ("Dividend Yield", "div", "{:.2f}%", "Jaarlijks dividend gedeeld door de huidige koers."),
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
    # TAB 4: RISICO, ZUIVERE BENCHMARK & WISHLIST
    # -----------------------------------------------------------------
    with tabs[3]:
        st.subheader("⚡ Zuivere Benchmark & Risicoprofiel")
        render_help_button(
            "Uitleg: TWR, Alpha, Drawdown, Sharpe, Beta & Correlatie",
            """
* **TWR (Time-Weighted Return):** Je pure beleggingsprestatie, gecorrigeerd voor wanneer je stort of verkoopt. Hierdoor kun je jezelf 100% eerlijk vergelijken met de wereldmarkt (VWCE) of S&P 500.
* **Alpha:** Het verschil tussen jouw TWR en de benchmark. Positief = jouw aandelenselectie verslaat de ETF.
* **DCA-grafiek:** Laat zien wat exact dezelfde euro's op exact dezelfde dagen in bijv. VWCE waard zouden zijn geweest (inclusief historische wisselkoersen én eerder verkochte aandelen).
* **Max Drawdown:** De grootste tussentijdse daling vanaf een piek tot het diepste dal. Goed om te weten hoeveel schommeling je maag aankan.
* **Sharpe & Sortino Ratio:** Hoeveel rendement je krijgt per eenheid risico. Boven **1,0** is goed; boven **1,5** is uitstekend. Sortino kijkt alleen naar *neerwaartse* schommelingen.
* **Gewogen Beta:** Hoe beweeglijk je portefeuille is t.o.v. de markt (1,00 = gelijk aan de markt; 1,20 = beweegt 20% heftiger omhoog én omlaag).
* **Correlatie-clusters (> 0,72):** Twee aandelen die bijna altijd tegelijk stijgen en dalen. Heb je er veel van, dan ben je minder gespreid dan je denkt.
            """,
        )

        if transactions:
            bc1, bc2 = st.columns([1.2, 1.2])
            bm_scope_lbl = bc1.radio("Scope:", ["Volledige Portefeuille (incl. ETF's)", "Alleen Losse Aandelen (Stock Picking)"], horizontal=True)
            bm_choice = bc2.selectbox(
                "Benchmark:",
                [("VWCE.DE", "Vanguard FTSE All-World (VWCE)"), ("WEBN.DE", "Amundi Prime All-World (WEBN)"), ("^GSPC", "S&P 500 (in hist. EUR)")],
                format_func=lambda x: x[1],
            )
            scope_code = "STOCKS_ONLY" if "Losse Aandelen" in bm_scope_lbl else "ALL"
            earliest_dt = min(t["date"] for t in transactions)
            start_str = max(earliest_dt - timedelta(days=5), date.today() - timedelta(days=365 * 5)).strftime("%Y-%m-%d")
            dl_tickers = tuple(sorted(set(all_tx_tickers) | {bm_choice[0]}))

            with st.spinner("Gevectoriseerde historie + historische FX ophalen..."):
                hist_eur_df, _ = fetch_historical_prices_and_fx(dl_tickers, start_str)

            bm_res = compute_historical_performance_and_benchmark(
                transactions, hist_eur_df, benchmark_ticker=bm_choice[0], scope=scope_code,
                risk_free_pct=float(settings.get("risk_free_rate_pct", 2.5)),
            )

            if bm_res:
                rk1, rk2, rk3, rk4, rk5 = st.columns(5)
                rk1.metric("Jouw TWR (Selectie)", f"{bm_res['twr_total_pct']:+.1f}%", f"Alpha vs BM: {bm_res['twr_alpha_pct']:+.1f}%")
                rk2.metric(f"DCA in {bm_choice[0]}", f"€ {bm_res['bm_final_eur']:,.0f}", f"Jouw waarde: € {bm_res['port_final_eur']:,.0f}", delta_color="off")
                rk3.metric("Max Drawdown", f"{bm_res['max_drawdown_pct']:.1f}%", f"Volatiliteit: {bm_res['volatility_pct']:.1f}%/jr", delta_color="off")
                rk4.metric("Sharpe Ratio", f"{bm_res['sharpe']:.2f}", f"Sortino: {bm_res['sortino']:.2f}", delta_color="off")

                scoped_p = [p for p in positions if (p["Type"] == "Aandeel" if scope_code == "STOCKS_ONLY" else True) and p.get("Beta") is not None]
                w_beta = (sum(p["Beta"] * p["Waarde (€)"] for p in scoped_p) / sum(p["Waarde (€)"] for p in scoped_p)) if scoped_p else 1.0
                rk5.metric("Gewogen Beta", f"{w_beta:.2f}", "Markt = 1.00", delta_color="off")

                df_c = bm_res["df"]
                fig_bm = go.Figure()
                fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["Netto Inleg (€)"], name="Netto Inleg (€)", line=dict(color=MATTE_COLORS["grey"], width=1.8, dash="dot")))
                fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["DCA Benchmark (€)"], name=f"DCA in {bm_choice[1]}", line=dict(color=MATTE_COLORS["orange"], width=2.4)))
                fig_bm.add_trace(go.Scatter(x=df_c["Datum"], y=df_c["Jouw Portefeuille (€)"], name="Jouw Portefeuille (incl. Div)", line=dict(color=MATTE_COLORS["green"], width=2.8)))
                fig_bm.update_layout(height=340, margin=dict(t=25, b=10, l=10, r=10), yaxis_title="Waarde (€)", hovermode="x unified", plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", legend=dict(orientation="h", y=1.06))
                fig_bm.update_xaxes(fixedrange=True)
                fig_bm.update_yaxes(fixedrange=True, gridcolor="rgba(128,128,128,0.15)")
                st.plotly_chart(fig_bm, use_container_width=True, config=PLOTLY_CONFIG, key="bm_chart")

                top_10 = [p["Ticker"] for p in positions[:10]]
                corr_df, clusters = compute_correlation_clusters(hist_eur_df, top_10, threshold=0.72)
                if corr_df is not None:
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
            st.info("Importeer eerst transacties om je benchmark- en risicoprofiel door te rekenen.")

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
    # TAB 5: BOX 3 (EXACT TEGENBEWIJS) & FIRE MET 2029+ TAX-DRAG
    # -----------------------------------------------------------------
    with tabs[4]:
        st.subheader("🇳🇱 Box 3 Vermogensbelasting & FIRE Simulator")
        render_help_button(
            "Uitleg: Box 3 Tegenbewijs & het nieuwe stelsel vanaf 2029",
            """
**1. Forfaitair vs. Tegenbewijs (2025 / 2026)**
* **Forfaitair:** De Belastingdienst rekent met een fictief rendement (~6% op beleggingen), maar je krijgt eerst je **heffingsvrij vermogen** (~€ 59.357 p.p., dubbel met fiscaal partner).
* **Tegenbewijs (Werkelijk Rendement):** Was je echte beursjaar slechter dan dat fictieve rendement? Dan mag je belasting betalen over je echte winst: `(Eindwaarde − Beginwaarde − Netto stortingen) + Dividend + Rente`. **Let op:** bij tegenbewijs geldt géén heffingsvrij vermogen — je betaalt 36% vanaf de eerste euro winst. Je kiest altijd het goedkoopste van de twee.

**2. FIRE Simulator met 2029+ Tax-Drag**
Vanaf 2029 wil Nederland over op **vermogensaanwasbelasting**: elk jaar 36% belasting over je ongerealiseerde koerswinst + dividend (boven een kleine vrijstelling van ~€ 1.800 p.p.). De grafiek laat zien hoeveel euro eindvermogen die jaarlijkse belasting (tax-drag) je kost t.o.v. bruto groei, en wat je op leeftijd 55–60 maandelijks kunt opnemen volgens de 4%-regel.
            """,
        )

        b_col1, b_col2 = st.columns(2)
        with b_col1:
            b3_year = st.selectbox("Belastingjaar", [2026, 2025], index=0)
            has_partner = st.checkbox("Fiscaal partner (verdubbelt heffingsvrij vermogen)", value=True)
            yr_ledger = extract_year_ledger_summary(transactions, b3_year)
            st.caption(f"Uit je transactie-grootboek ({b3_year}): netto stortingen **€ {yr_ledger['net_deposits_eur']:,.2f}**, dividend **€ {yr_ledger['dividends_eur']:,.2f}**.")

            bel_jan1 = st.number_input("Beleggingen 1 januari (€)", 0.0, 5_000_000.0, round(max(0.0, total_val - yr_ledger["net_deposits_eur"]), 0), 1000.0)
            spaar_jan1 = st.number_input("Spaargeld 1 januari (€)", 0.0, 5_000_000.0, float(cash_eur), 1000.0)
            schuld_jan1 = st.number_input("Box 3 Schulden 1 januari (€)", 0.0, 5_000_000.0, 0.0, 1000.0)

        with b_col2:
            bel_dec31 = st.number_input("Beleggingen 31 december / Huidig (€)", 0.0, 5_000_000.0, round(total_val, 0), 1000.0)
            net_stort = st.number_input("Netto Stortingen in dit jaar (Koop − Verkoop, €)", -1_000_000.0, 1_000_000.0, float(yr_ledger["net_deposits_eur"]), 250.0)
            ontv_div = st.number_input("Ontvangen Dividend in dit jaar (€)", 0.0, 500_000.0, float(yr_ledger["dividends_eur"]), 50.0)
            ontv_rente = st.number_input("Ontvangen Spaarrente in dit jaar (€)", 0.0, 100_000.0, round(spaar_jan1 * 0.025, 0), 50.0)

        b3 = calculate_box3_comparison(
            b3_year, has_partner, bel_jan1, spaar_jan1, schuld_jan1,
            bel_dec31, net_stort, ontv_div, ontv_rente,
        )
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Forfaitaire Belasting", f"€ {b3['tax_forfaitair']:,.2f}", f"Grondslag: € {b3['grondslag']:,.0f}", delta_color="off")
        m2.metric("Werkelijk Rendement", f"€ {b3['werkelijk_rendement']:+,.2f}", f"Koerswinst: € {b3['koerswinst_beleggingen']:+,.0f}", delta_color="off")
        m3.metric("Tegenbewijs Belasting (36%)", f"€ {b3['tax_werkelijk']:,.2f}", "Geen heffingsvrij vermogen", delta_color="off")
        m4.metric("Laagste Belasting", f"€ {b3['optimal_tax']:,.2f}", f"Kies: {b3['best_regime']} (Bespaar € {b3['besparing']:,.0f})")

        st.divider()
        st.subheader("🚀 FIRE & Vervroegd Pensioen Simulator (incl. Box 3 2029+ Tax-Drag)")
        fc1, fc2 = st.columns([1.0, 2.0])
        with fc1:
            f_age = st.number_input("Huidige leeftijd", 18, 70, 37, 1)
            f_cap = st.number_input("Startkapitaal (€)", 0.0, 5_000_000.0, round(total_val + cash_eur, 0), 1000.0)
            f_mnd = st.number_input("Maandelijkse inleg (€)", 0.0, 25000.0, round(float(settings["weekly_dca_eur"]) * 4.33, 0), 50.0)
            f_yrs = st.slider("Horizon (jaren)", 5, 35, 20)
            f_roi = st.slider("Verwacht bruto rendement (%/jr)", 3.0, 13.0, 8.0, 0.5)
            f_fire_mnd = st.number_input("Gewenst netto inkomen p/m (4%-regel, €)", 500.0, 15000.0, 2500.0, 100.0)

        with fc2:
            df_fire = simulate_fire_with_tax_drag(
                start_capital=f_cap, monthly_deposit=f_mnd, current_age=int(f_age),
                years=int(f_yrs), expected_return_pct=f_roi, has_partner=has_partner,
                switch_to_2029_regime=True,
            )
            fire_target = f_fire_mnd * 12 * 25
            fig_f = go.Figure()
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["Eigen Inleg (€)"], name="Eigen Inleg", line=dict(color=MATTE_COLORS["grey"], width=2, dash="dot")))
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["Bruto (Zonder Box 3)"], name="Bruto (Zonder Box 3)", line=dict(color=MATTE_COLORS["green"], width=2.4, dash="dash")))
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["Forfaitair Stelsel"], name="Huidig Forfaitair", line=dict(color=MATTE_COLORS["blue"], width=2.4)))
            fig_f.add_trace(go.Scatter(x=df_fire["Leeftijd"], y=df_fire["NL Pad (2029+ Aanwas)"], name="NL Pad (2029+ Aanwas 36%)", line=dict(color=MATTE_COLORS["orange"], width=3)))
            fig_f.add_hline(y=fire_target, line_dash="dot", line_color=MATTE_COLORS["red"], annotation_text=f"FIRE Doel: € {fire_target:,.0f}")
            fig_f.update_layout(
                height=360, margin=dict(t=35, b=15, l=10, r=10),
                xaxis_title="Leeftijd", yaxis_title="Vermogen (€)", hovermode="x unified",
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                legend=dict(orientation="h", y=1.08),
            )
            fig_f.update_xaxes(fixedrange=True)
            fig_f.update_yaxes(fixedrange=True, gridcolor="rgba(128,128,128,0.15)")
            st.plotly_chart(fig_f, use_container_width=True, config=PLOTLY_CONFIG, key="fire_tax_chart")

            last_r = df_fire.iloc[-1]
            tax_drag_eur = float(last_r["Bruto (Zonder Box 3)"] - last_r["NL Pad (2029+ Aanwas)"])
            st.info(
                f"Op leeftijd **{int(last_r['Leeftijd'])}**: netto vermogen onder 2029+ aanwasstelsel is **€ {last_r['NL Pad (2029+ Aanwas)']:,.0f}** "
                f"(4% opname: **€ {(last_r['NL Pad (2029+ Aanwas)'] * 0.04) / 12:,.0f} / mnd**). "
                f"Totale Box 3 tax-drag t.o.v. bruto groei: **€ {tax_drag_eur:,.0f}**."
            )


if st.session_state.get("authentication_status") is False:
    st.error("Gebruikersnaam of wachtwoord is onjuist.")
elif st.session_state.get("authentication_status") is None:
    st.warning("Voer je inloggegevens in om Aandelen Cockpit Pro te openen.")
elif st.session_state.get("authentication_status"):
    render_dashboard()
