DB_FILE = "portfolio.db"
LEGACY_JSON_FILE = "portfolio_db.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}

FINVIZ_URL = "https://finviz.com/quote.ashx"
YAHOO_SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"

DEFAULT_SETTINGS = {
    "cash_eur": 0.0,
    "target_etf_pct": 25.0,
    "max_position_cap_pct": 10.0,
    "weekly_dca_eur": 250.0,
    "default_benchmark": "WEBN.DE",
    "risk_free_rate_pct": 2.5,
    "include_fees_in_cost": True,
    "prefer_eur_xetra": True,
}

# Directe Europese EUR-noteringen (Xetra/Frankfurt) voor 1-op-1 aansluiting op Trade Republic
TICKER_TO_EUR_XETRA = {
    "MSFT": "MSF.DE",
    "AMZN": "AMZ.DE",
    "GOOGL": "ABEA.DE",
    "NVDA": "NVD.DE",
    "AMD": "AMD.DE",
    "ORCL": "ORC.DE",
    "CRM": "FOO.DE",
    "NOW": "4S0.DE",
    "LLY": "LLY.DE",
    "JNJ": "JNJ.DE",
    "PYPL": "2PP.DE",
    "PEP": "PEP.DE",
    "PFE": "PFE.DE",
    "BABA": "AHLA.DE",
    "JD": "013A.DE",
    "BIDU": "B1C.DE",
    "TCEHY": "NNND.DE",
    "NOVO-B.CO": "NOVC.DE",
    "PDD": "0DD.F",
    "DIS": "WDP.DE",
    "INTC": "INL.DE",
    "NKE": "NKE.DE",
}

# Mapping van Europese/Xetra tickers naar US-equivalent voor Finviz & rijke fundamentals
EU_TO_US_MAP = {
    "HEIA.AS": "HEINY", "HEI.DE": "HEINY", "AD.AS": "ADRNY", "UNA.AS": "UL",
    "VOW3.DE": "VWAGY", "ADS.DE": "ADDYY", "BMW.DE": "BMWYY", "DTE.DE": "DTEGY",
    "SIE.DE": "SIEGY", "ALV.DE": "ALIZY", "AIR.PA": "EADSY", "MC.PA": "LVMUY",
    "OR.PA": "LRLCY", "ASML.AS": "ASML", "PHIA.AS": "PHG", "INGA.AS": "ING",
    "MT.AS": "MT", "2PP.DE": "PYPL", "NOVO-B.CO": "NVO", "NOVO-B.DE": "NVO",
    "NOVC.DE": "NVO", "BESI.AS": "BESIY", "0DD.F": "PDD", "SHELL.AS": "SHEL",
    "WKL.AS": "WTKWY", "9PDA.DU": "PROSY", "PRX.AS": "PROSY", "ADYEN.AS": "ADYEY",
    "ASM.AS": "ASMIY", "TKWY.AS": "JTKWY", "SAP.DE": "SAP", "SAN.PA": "SNY",
    "TTE.PA": "TTE", "AZN.L": "AZN", "HSBA.L": "HSBC", "BP.L": "BP", "RIO.L": "RIO",
    "REL.L": "RELX", "REN.AS": "RELX", "NESN.SW": "NSRGY", "ROG.SW": "RHHBY",
    "NOVN.SW": "NVS", "MSF.DE": "MSFT", "AMZ.DE": "AMZN", "ABEA.DE": "GOOGL",
    "NVD.DE": "NVDA", "AMD.DE": "AMD", "ORC.DE": "ORCL", "FOO.DE": "CRM",
    "4S0.DE": "NOW", "LLY.DE": "LLY", "PEP.DE": "PEP", "PFE.DE": "PFE",
    "JNJ.DE": "JNJ", "AHLA.DE": "BABA", "013A.DE": "JD", "B1C.DE": "BIDU",
    "NNND.DE": "TCEHY", "SSUN.F": "SSNLF", "WDP.DE": "DIS", "INL.DE": "INTC",
    "NKE.DE": "NKE",
}

ISIN_TO_YF = {
    "IE00BK5BQT80": "VWCE.DE",
    "IE0003XJA0J9": "WEBN.DE",
    "NL0010273215": "ASML.AS",
    "NL0012866412": "BESI.AS",
    "NL0000395903": "WKL.AS",
    "NL0000009165": "HEIA.AS",
    "NL0012015705": "TKWY.AS",
    "GB00BP6MXD84": "SHELL.AS",
    "DK0062498333": "NOVO-B.CO",
    "US6701002056": "NVO",
    "ES0119037010": "CBAV.MC",
    "DE0007664005": "VOW3.DE",
    "US7960508882": "SSUN.F",
    "US0567521085": "BIDU",
    "US7223041028": "PDD",
    "US01609W1027": "BABA",
    "US47215P1066": "JD",
    "KYG875721634": "TCEHY",
    "KYG4124C1096": "GRAB",
    "US4280501085": "HSAI",
    "US67066G1040": "NVDA",
    "US0079031078": "AMD",
    "US0231351067": "AMZN",
    "US02079K3059": "GOOGL",
    "US5949181045": "MSFT",
    "US68389X1054": "ORCL",
    "US79466L3024": "CRM",
    "US81762P1021": "NOW",
    "US5324571083": "LLY",
    "US7134481081": "PEP",
    "US7170811035": "PFE",
    "US4781601046": "JNJ",
    "US70450Y1038": "PYPL",
    "US2546871060": "DIS",
    "US4581401001": "INTC",
    "US6541061031": "NKE",
    "US8336351056": "SQM",
    "US5504241051": "LAZR",
    "US5504243032": "LAZR",
}

KNOWN_TICKER_META = {
    "VWCE.DE": {"sector": "Wereld ETF", "country": "Wereldwijd", "type": "ETF", "name": "Vanguard FTSE All-World"},
    "WEBN.DE": {"sector": "Wereld ETF", "country": "Wereldwijd", "type": "ETF", "name": "Amundi Prime All-World"},
    "ASML.AS": {"sector": "Technology", "country": "Netherlands", "name": "ASML Holding"},
    "ASML": {"sector": "Technology", "country": "Netherlands", "name": "ASML Holding"},
    "BESI.AS": {"sector": "Technology", "country": "Netherlands", "name": "BE Semiconductor"},
    "WKL.AS": {"sector": "Industrials", "country": "Netherlands", "name": "Wolters Kluwer"},
    "HEIA.AS": {"sector": "Consumer Defensive", "country": "Netherlands", "name": "Heineken"},
    "TKWY.AS": {"sector": "Consumer Cyclical", "country": "Netherlands", "name": "Just Eat Takeaway"},
    "SHELL.AS": {"sector": "Energy", "country": "United Kingdom", "name": "Shell PLC"},
    "NOVO-B.CO": {"sector": "Healthcare", "country": "Denmark", "name": "Novo Nordisk"},
    "NVO": {"sector": "Healthcare", "country": "Denmark", "name": "Novo Nordisk"},
    "CBAV.MC": {"sector": "Healthcare", "country": "Spain", "name": "Clínica Baviera"},
    "VOW3.DE": {"sector": "Consumer Cyclical", "country": "Germany", "name": "Volkswagen AG"},
    "SSUN.F": {"sector": "Technology", "country": "South Korea", "name": "Samsung Electronics"},
    "BIDU": {"sector": "Communication Services", "country": "China", "name": "Baidu"},
    "PDD": {"sector": "Consumer Cyclical", "country": "China", "name": "PDD Holdings"},
    "BABA": {"sector": "Consumer Cyclical", "country": "China", "name": "Alibaba Group"},
    "JD": {"sector": "Consumer Cyclical", "country": "China", "name": "JD.com"},
    "TCEHY": {"sector": "Communication Services", "country": "China", "name": "Tencent Holdings"},
    "GRAB": {"sector": "Technology", "country": "Singapore", "name": "Grab Holdings"},
    "HSAI": {"sector": "Technology", "country": "China", "name": "Hesai Group"},
    "NVDA": {"sector": "Technology", "country": "United States", "name": "NVIDIA"},
    "AMD": {"sector": "Technology", "country": "United States", "name": "AMD"},
    "AMZN": {"sector": "Consumer Cyclical", "country": "United States", "name": "Amazon"},
    "GOOGL": {"sector": "Communication Services", "country": "United States", "name": "Alphabet"},
    "MSFT": {"sector": "Technology", "country": "United States", "name": "Microsoft"},
    "ORCL": {"sector": "Technology", "country": "United States", "name": "Oracle"},
    "CRM": {"sector": "Technology", "country": "United States", "name": "Salesforce"},
    "NOW": {"sector": "Technology", "country": "United States", "name": "ServiceNow"},
    "LLY": {"sector": "Healthcare", "country": "United States", "name": "Eli Lilly"},
    "PEP": {"sector": "Consumer Defensive", "country": "United States", "name": "PepsiCo"},
    "PFE": {"sector": "Healthcare", "country": "United States", "name": "Pfizer"},
    "JNJ": {"sector": "Healthcare", "country": "United States", "name": "Johnson & Johnson"},
    "PYPL": {"sector": "Financial Services", "country": "United States", "name": "PayPal"},
    "DIS": {"sector": "Communication Services", "country": "United States", "name": "Walt Disney"},
    "INTC": {"sector": "Technology", "country": "United States", "name": "Intel"},
    "NKE": {"sector": "Consumer Cyclical", "country": "United States", "name": "Nike"},
    "SQM": {"sector": "Basic Materials", "country": "Chile", "name": "SQM"},
    "LAZR": {"sector": "Consumer Cyclical", "country": "United States", "name": "Luminar"},
}

ETF_LOOKTHROUGH = {
    "DEFAULT_WORLD": {
        "regions": {
            "United States": 0.62, "Europe": 0.15, "Japan": 0.06,
            "China & EM Asia": 0.10, "Overig Wereld": 0.07,
        },
        "sectors": {
            "Technology": 0.25, "Financial Services": 0.16, "Healthcare": 0.11,
            "Consumer Cyclical": 0.11, "Industrials": 0.11, "Communication Services": 0.08,
            "Consumer Defensive": 0.06, "Energy": 0.04, "Basic Materials": 0.04, "Overig": 0.04,
        },
        "currencies": {
            "USD": 0.63, "EUR": 0.09, "JPY": 0.06, "GBP": 0.04, "Overig": 0.18,
        },
    }
}

FALLBACK_EUR_RATES = {
    "EUR": 1.0, "USD": 0.92, "DKK": 0.13405, "GBP": 1.18,
    "CHF": 1.06, "SEK": 0.088, "NOK": 0.085, "CAD": 0.67,
    "HKD": 0.118, "JPY": 0.0061, "AUD": 0.60, "CNY": 0.128,
}

MATTE_COLORS = {
    "blue": "#2563EB", "green": "#10B981", "red": "#EF4444", "yellow": "#F59E0B",
    "charcoal": "#475569", "orange": "#F97316", "purple": "#8B5CF6", "grey": "#64748B",
}

SECTOR_COLORS = {
    "Technology": "#2563EB", "Financial Services": "#475569", "Healthcare": "#10B981",
    "Consumer Cyclical": "#F97316", "Industrials": "#8B5CF6", "Consumer Defensive": "#06B6D4",
    "Energy": "#F59E0B", "Communication Services": "#EC4899", "Real Estate": "#14B8A6",
    "Basic Materials": "#6366F1", "Utilities": "#84CC16", "Wereld ETF": "#64748B",
    "Overig": "#94A3B8",
}

COUNTRY_COLORS = [
    "#2563EB", "#10B981", "#F59E0B", "#8B5CF6", "#EC4899",
    "#06B6D4", "#F97316", "#64748B", "#14B8A6", "#6366F1",
]

PLOTLY_CONFIG = {"displayModeBar": False, "scrollZoom": False}
