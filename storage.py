import os
import json
import hashlib
import sqlite3
import threading
from datetime import datetime, date
import pandas as pd

from config import DB_FILE, LEGACY_JSON_FILE, DEFAULT_SETTINGS, ISIN_TO_YF

DB_LOCK = threading.RLock()


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def parse_date_safe(val) -> date | None:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s.lower() in ("nan", "nat", "none"):
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s.split("T")[0].split(" ")[0], fmt).date()
        except Exception:
            continue
    try:
        return pd.to_datetime(s).date()
    except Exception:
        return None


def make_tx_hash(dt_str: str, isin: str, ticker: str, tx_type: str, shares: float, amount_eur: float, seq: int = 0) -> str:
    raw = f"{dt_str}|{isin.upper()}|{ticker.upper()}|{tx_type.upper()}|{shares:.6f}|{amount_eur:.2f}|{seq}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def init_db() -> None:
    with DB_LOCK:
        with _get_conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tx_hash TEXT UNIQUE NOT NULL,
                    tx_date TEXT NOT NULL,
                    isin TEXT DEFAULT '',
                    ticker TEXT NOT NULL,
                    tx_type TEXT NOT NULL,
                    asset_class TEXT DEFAULT 'STOCK',
                    shares REAL DEFAULT 0.0,
                    price_eur REAL DEFAULT 0.0,
                    amount_eur REAL DEFAULT 0.0,
                    fee_eur REAL DEFAULT 0.0,
                    tax_eur REAL DEFAULT 0.0,
                    source TEXT DEFAULT 'csv'
                );

                CREATE TABLE IF NOT EXISTS thesis_notes (
                    ticker TEXT PRIMARY KEY,
                    why_own TEXT DEFAULT '',
                    buy_rule TEXT DEFAULT '',
                    sell_rule TEXT DEFAULT '',
                    updated_at TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS wishlist (
                    ticker TEXT PRIMARY KEY,
                    name TEXT DEFAULT '',
                    target_buy REAL DEFAULT 0.0,
                    currency TEXT DEFAULT 'EUR',
                    notes TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS kv_store (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
            if "tax_eur" not in cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN tax_eur REAL DEFAULT 0.0")
                conn.commit()
            _migrate_legacy_json_if_needed(conn)


def _migrate_legacy_json_if_needed(conn: sqlite3.Connection) -> None:
    tx_cnt = conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"]
    has_settings = conn.execute("SELECT 1 FROM kv_store WHERE key='settings'").fetchone()
    if tx_cnt > 0 or has_settings or not os.path.exists(LEGACY_JSON_FILE):
        return
    try:
        with open(LEGACY_JSON_FILE, "r", encoding="utf-8") as f:
            legacy = json.load(f)
        import_backup_dict(legacy, conn=conn, replace_tx=False)
    except Exception:
        pass


def load_settings() -> dict:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            row = conn.execute("SELECT value_json FROM kv_store WHERE key='settings'").fetchone()
            merged = DEFAULT_SETTINGS.copy()
            if row:
                try:
                    merged.update(json.loads(row["value_json"]))
                except Exception:
                    pass
            return merged


def save_settings(settings: dict) -> None:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO kv_store (key, value_json) VALUES ('settings', ?)",
                (json.dumps(settings, ensure_ascii=False),),
            )
            conn.commit()


def load_tr_cash_summary() -> dict:
    """Laadt opgeslagen Trade Republic spaarsaldo's (per 1 jan & huidig) en jaarlijkse spaarrente uit CSV."""
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            row = conn.execute("SELECT value_json FROM kv_store WHERE key='tr_cash_summary'").fetchone()
            if row:
                try:
                    return json.loads(row["value_json"])
                except Exception:
                    pass
            return {
                "jan1_balance_by_year": {},
                "interest_by_year": {},
                "current_cash_eur": 0.0,
                "last_csv_date": None,
            }


def save_tr_cash_summary(summary: dict) -> None:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO kv_store (key, value_json) VALUES ('tr_cash_summary', ?)",
                (json.dumps(summary, ensure_ascii=False),),
            )
            conn.commit()


def load_custom_isin_map() -> dict:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            row = conn.execute("SELECT value_json FROM kv_store WHERE key='custom_isin_map'").fetchone()
            if row:
                try:
                    return json.loads(row["value_json"])
                except Exception:
                    pass
            return {}


def save_custom_isin_map(mapping: dict) -> None:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO kv_store (key, value_json) VALUES ('custom_isin_map', ?)",
                (json.dumps(mapping, ensure_ascii=False),),
            )
            conn.commit()


def get_effective_isin_map() -> dict:
    m = ISIN_TO_YF.copy()
    m.update(load_custom_isin_map())
    return m


def load_transactions() -> list[dict]:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            rows = conn.execute("SELECT * FROM transactions ORDER BY tx_date ASC, id ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["date"] = parse_date_safe(d["tx_date"]) or date.today()
                d["tax_eur"] = float(d.get("tax_eur") or 0.0)
                out.append(d)
            return out


def upsert_transactions(tx_list: list[dict], replace_all: bool = False) -> tuple[int, int]:
    init_db()
    added, skipped = 0, 0
    with DB_LOCK:
        with _get_conn() as conn:
            if replace_all:
                conn.execute("DELETE FROM transactions")
            for tx in tx_list:
                try:
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO transactions
                        (tx_hash, tx_date, isin, ticker, tx_type, asset_class, shares, price_eur, amount_eur, fee_eur, tax_eur, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tx["tx_hash"],
                            tx["tx_date"],
                            tx.get("isin", ""),
                            tx["ticker"],
                            tx["tx_type"],
                            tx.get("asset_class", "STOCK"),
                            float(tx.get("shares", 0.0)),
                            float(tx.get("price_eur", 0.0)),
                            float(tx.get("amount_eur", 0.0)),
                            float(tx.get("fee_eur", 0.0)),
                            float(tx.get("tax_eur", 0.0)),
                            tx.get("source", "csv"),
                        ),
                    )
                    if cur.rowcount > 0:
                        added += 1
                    else:
                        skipped += 1
                except Exception:
                    skipped += 1
            conn.commit()
    return added, skipped


def add_manual_transaction(
    tx_date: date,
    ticker: str,
    tx_type: str,
    shares: float,
    amount_eur: float,
    asset_class: str = "STOCK",
    isin: str = "",
    fee_eur: float = 0.0,
    tax_eur: float = 0.0,
) -> None:
    dt_str = tx_date.strftime("%Y-%m-%d")
    price_eur = (amount_eur / abs(shares)) if abs(shares) > 1e-9 else 0.0
    seq = int(datetime.now().timestamp() * 1000) % 100000
    tx_hash = make_tx_hash(dt_str, isin, ticker, tx_type, shares, amount_eur, seq=seq)
    upsert_transactions([{
        "tx_hash": tx_hash,
        "tx_date": dt_str,
        "isin": isin.strip().upper(),
        "ticker": ticker.strip().upper(),
        "tx_type": tx_type.upper(),
        "asset_class": asset_class,
        "shares": float(shares),
        "price_eur": round(price_eur, 6),
        "amount_eur": float(amount_eur),
        "fee_eur": float(fee_eur),
        "tax_eur": float(tax_eur),
        "source": "manual",
    }])


def delete_transaction(tx_id: int) -> None:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            conn.execute("DELETE FROM transactions WHERE id = ?", (int(tx_id),))
            conn.commit()


def remap_ticker_in_transactions(old_identifier: str, new_ticker: str) -> int:
    init_db()
    old_up = old_identifier.strip().upper()
    new_up = new_ticker.strip().upper()
    with DB_LOCK:
        with _get_conn() as conn:
            cur = conn.execute(
                "UPDATE transactions SET ticker = ? WHERE UPPER(isin) = ? OR UPPER(ticker) = ?",
                (new_up, old_up, old_up),
            )
            conn.commit()
            return cur.rowcount


def load_thesis_map() -> dict[str, dict]:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            rows = conn.execute("SELECT * FROM thesis_notes").fetchall()
            return {r["ticker"]: dict(r) for r in rows}


def save_thesis(ticker: str, why_own: str, buy_rule: str, sell_rule: str) -> None:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO thesis_notes (ticker, why_own, buy_rule, sell_rule, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ticker.strip().upper(), why_own, buy_rule, sell_rule, datetime.now().strftime("%Y-%m-%d %H:%M")),
            )
            conn.commit()


def load_wishlist() -> list[dict]:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            rows = conn.execute("SELECT * FROM wishlist ORDER BY ticker ASC").fetchall()
            return [dict(r) for r in rows]


def save_wishlist(items: list[dict]) -> None:
    init_db()
    with DB_LOCK:
        with _get_conn() as conn:
            conn.execute("DELETE FROM wishlist")
            for w in items:
                t = str(w.get("ticker", "")).strip().upper()
                if not t:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO wishlist (ticker, name, target_buy, currency, notes) VALUES (?, ?, ?, ?, ?)",
                    (t, str(w.get("name", t)), float(w.get("target_buy", 0.0)), str(w.get("currency", "EUR")), str(w.get("notes", ""))),
                )
            conn.commit()


# =====================================================================
# TRADE REPUBLIC CSV PARSER (AANDELEN + SPAARSALDO + SPAARRENTE)
# =====================================================================
def _to_float_eu(val) -> float:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace("€", "").replace(" ", "")
    if not s or s.lower() in ("nan", "none", "-"):
        return 0.0
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except Exception:
        return 0.0


def _extract_tr_cash_summary(df: pd.DataFrame, c_date: str, c_type: str, c_amount: str | None, c_fee: str | None, c_tax: str | None) -> dict:
    """
    Reconstrueert uit alle kasregels van de Trade Republic CSV (stortingen, kaarttransacties,
    aankopen, verkopen, rente, dividend, saveback) exact:
      - Het TR-spaarsaldo op 1 januari (peildatum 00:00 = eindsaldo 31-12 voorgaand jaar)
      - De ontvangen TR-spaarrente (`INTEREST_PAYMENT`) per kalenderjaar
      - Het actuele TR-spaarsaldo
    """
    if not c_amount:
        return {}
    work = df.copy()
    work["_dt"] = pd.to_datetime(work[c_date].astype(str).str.slice(0, 10), errors="coerce")
    work = work.dropna(subset=["_dt"])
    if work.empty:
        return {}

    work["_type"] = work[c_type].astype(str).str.strip().str.upper()
    work["_amt"] = work[c_amount].apply(_to_float_eu)
    work["_fee"] = work[c_fee].apply(_to_float_eu) if c_fee else 0.0
    work["_tax"] = work[c_tax].apply(_to_float_eu) if c_tax else 0.0
    work["_fee_signed"] = work["_fee"].apply(lambda x: -abs(x) if x != 0 else 0.0)
    work["_tax_signed"] = work["_tax"].apply(lambda x: -abs(x) if x != 0 else 0.0)
    work["_cash_delta"] = work["_amt"] + work["_fee_signed"] + work["_tax_signed"]

    min_y = int(work["_dt"].dt.year.min())
    max_y = int(work["_dt"].dt.year.max())

    jan1_bal: dict[str, float] = {}
    interest_by_year: dict[str, float] = {}
    for y in range(min_y, max_y + 2):
        cutoff = pd.Timestamp(f"{y - 1}-12-31")
        bal = float(work[work["_dt"] <= cutoff]["_cash_delta"].sum())
        jan1_bal[str(y)] = round(max(0.0, bal), 2)

    ip = work[work["_type"] == "INTEREST_PAYMENT"]
    for y in range(min_y, max_y + 1):
        interest_by_year[str(y)] = round(float(ip[ip["_dt"].dt.year == y]["_amt"].sum()), 2)

    current_cash = round(max(0.0, float(work["_cash_delta"].sum())), 2)
    last_dt = work["_dt"].max().strftime("%Y-%m-%d")
    return {
        "jan1_balance_by_year": jan1_bal,
        "interest_by_year": interest_by_year,
        "current_cash_eur": current_cash,
        "last_csv_date": last_dt,
    }


def parse_tr_csv(uploaded_file) -> tuple[list[dict], list[str], dict]:
    """
    Leest Trade Republic CSV-exports exact in:
      - Slaat netto-nul MIGRATION-rijen over
      - Neemt `fee` en `tax` (bronbelasting op dividend) mee
      - Extraheert automatisch TR-spaarsaldo (1 januari & huidig) + jaarlijkse spaarrente
    Retourneert `(parsed_txs, unmapped_isins, tr_cash_summary)`.
    """
    df = pd.read_csv(uploaded_file)
    cols_lower = {c.lower().strip(): c for c in df.columns}

    def _col(*names):
        for n in names:
            if n in cols_lower:
                return cols_lower[n]
        return None

    c_dt = _col("datetime", "timestamp")
    c_date = _col("date", "datum", "timestamp")
    c_type = _col("type", "transaction_type", "actie")
    c_sym = _col("symbol", "isin", "ticker")
    c_class = _col("asset_class", "assetclass", "class", "category")
    c_shares = _col("shares", "quantity", "aantal")
    c_price = _col("price", "koers")
    c_amount = _col("amount", "value", "total", "bedrag")
    c_fee = _col("fee", "fees", "commission", "kosten")
    c_tax = _col("tax", "belasting", "withholding_tax")

    if not c_date or not c_type or not c_sym:
        raise ValueError("CSV mist verplichte kolommen (date, type, symbol/isin).")

    cash_summary = _extract_tr_cash_summary(df, c_date, c_type, c_amount, c_fee, c_tax)

    isin_map = get_effective_isin_map()
    valid_types = {"BUY", "SELL", "DIVIDEND", "SPLIT", "REVERSE_SPLIT"}
    parsed_txs = []
    unmapped = set()
    dup_counter: dict[tuple, int] = {}

    df_sorted = df.copy()
    df_sorted["_dt_only"] = df_sorted[c_date].apply(lambda x: parse_date_safe(x) or date(1970, 1, 1))
    if c_dt:
        df_sorted["_ts_sort"] = df_sorted[c_dt].astype(str)
        df_sorted = df_sorted.sort_values(["_dt_only", "_ts_sort"], kind="mergesort")
    else:
        df_sorted = df_sorted.sort_values("_dt_only", kind="mergesort")

    for _, row in df_sorted.iterrows():
        raw_type = str(row[c_type]).strip().upper()
        if raw_type not in valid_types:
            continue

        a_class = str(row[c_class]).strip().upper() if c_class and not pd.isna(row[c_class]) else "STOCK"
        if a_class not in ("STOCK", "FUND", "ETF", "EQUITY", ""):
            continue
        norm_class = "FUND" if a_class in ("FUND", "ETF") else "STOCK"

        isin = str(row[c_sym]).strip().upper()
        if not isin or isin == "NAN":
            continue

        ticker = isin_map.get(isin, isin)
        if ticker == isin and len(isin) == 12 and isin[:2].isalpha():
            unmapped.add(isin)

        dt_val = row["_dt_only"]
        dt_str = dt_val.strftime("%Y-%m-%d")
        shares_raw = _to_float_eu(row[c_shares]) if c_shares else 0.0
        price_raw = _to_float_eu(row[c_price]) if c_price else 0.0
        amount_raw = _to_float_eu(row[c_amount]) if c_amount else 0.0
        fee_raw = abs(_to_float_eu(row[c_fee])) if c_fee else 0.0
        tax_raw = abs(_to_float_eu(row[c_tax])) if c_tax else 0.0

        amount_eur = abs(amount_raw) if abs(amount_raw) > 1e-9 else abs(shares_raw * price_raw)
        if raw_type in ("BUY", "SELL"):
            shares_val = abs(shares_raw)
        else:
            shares_val = shares_raw

        price_eur = price_raw if price_raw > 0 else (amount_eur / abs(shares_val) if abs(shares_val) > 1e-9 else 0.0)

        sig = (dt_str, isin, raw_type, round(shares_val, 6), round(amount_eur, 2))
        seq = dup_counter.get(sig, 0)
        dup_counter[sig] = seq + 1

        parsed_txs.append({
            "tx_hash": make_tx_hash(dt_str, isin, ticker, raw_type, shares_val, amount_eur, seq=seq),
            "tx_date": dt_str,
            "isin": isin,
            "ticker": ticker,
            "tx_type": raw_type,
            "asset_class": norm_class,
            "shares": shares_val,
            "price_eur": round(price_eur, 6),
            "amount_eur": round(amount_eur, 4),
            "fee_eur": round(fee_raw, 4),
            "tax_eur": round(tax_raw, 4),
            "source": "tr_csv",
        })

    return parsed_txs, sorted(unmapped), cash_summary


def export_backup_json() -> str:
    data = {
        "schema_version": 2,
        "exported_at": datetime.now().isoformat(),
        "settings": load_settings(),
        "tr_cash_summary": load_tr_cash_summary(),
        "custom_isin_map": load_custom_isin_map(),
        "transactions": [
            {k: v for k, v in t.items() if k not in ("id", "date")}
            for t in load_transactions()
        ],
        "thesis_notes": list(load_thesis_map().values()),
        "wishlist": load_wishlist(),
    }
    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


def import_backup_dict(data: dict, conn: sqlite3.Connection | None = None, replace_tx: bool = True) -> None:
    if not isinstance(data, dict):
        return

    if isinstance(data.get("settings"), dict):
        merged = DEFAULT_SETTINGS.copy()
        merged.update(data["settings"])
        if "max_weight_alert" in data["settings"] and "max_position_cap_pct" not in data["settings"]:
            merged["max_position_cap_pct"] = float(data["settings"]["max_weight_alert"])
        if conn is not None:
            conn.execute("INSERT OR REPLACE INTO kv_store (key, value_json) VALUES ('settings', ?)", (json.dumps(merged),))
        else:
            save_settings(merged)

    if isinstance(data.get("tr_cash_summary"), dict):
        if conn is not None:
            conn.execute("INSERT OR REPLACE INTO kv_store (key, value_json) VALUES ('tr_cash_summary', ?)", (json.dumps(data["tr_cash_summary"]),))
        else:
            save_tr_cash_summary(data["tr_cash_summary"])

    if isinstance(data.get("custom_isin_map"), dict):
        if conn is not None:
            conn.execute("INSERT OR REPLACE INTO kv_store (key, value_json) VALUES ('custom_isin_map', ?)", (json.dumps(data["custom_isin_map"]),))
        else:
            save_custom_isin_map(data["custom_isin_map"])

    raw_w = data.get("wishlist", data.get("w", []))
    if isinstance(raw_w, list):
        clean_w = []
        for item in raw_w:
            if isinstance(item, str):
                clean_w.append({"ticker": item.strip().upper(), "name": item.strip().upper(), "target_buy": 0.0, "currency": "EUR", "notes": ""})
            elif isinstance(item, dict) and (item.get("ticker") or item.get("symbol")):
                t = str(item.get("ticker") or item.get("symbol")).strip().upper()
                clean_w.append({
                    "ticker": t,
                    "name": str(item.get("name", t)),
                    "target_buy": float(item.get("target_buy", 0.0) or 0.0),
                    "currency": str(item.get("currency", "EUR")),
                    "notes": str(item.get("notes", "")),
                })
        if conn is not None:
            conn.execute("DELETE FROM wishlist")
            for w in clean_w:
                conn.execute(
                    "INSERT OR REPLACE INTO wishlist (ticker, name, target_buy, currency, notes) VALUES (?, ?, ?, ?, ?)",
                    (w["ticker"], w["name"], w["target_buy"], w["currency"], w["notes"]),
                )
        else:
            save_wishlist(clean_w)

    if isinstance(data.get("thesis_notes"), list):
        for n in data["thesis_notes"]:
            if isinstance(n, dict) and n.get("ticker"):
                if conn is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO thesis_notes (ticker, why_own, buy_rule, sell_rule, updated_at) VALUES (?, ?, ?, ?, ?)",
                        (n["ticker"], n.get("why_own", ""), n.get("buy_rule", ""), n.get("sell_rule", ""), n.get("updated_at", "")),
                    )
                else:
                    save_thesis(n["ticker"], n.get("why_own", ""), n.get("buy_rule", ""), n.get("sell_rule", ""))

    tx_to_insert = []
    raw_txs = data.get("transactions", [])
    if isinstance(raw_txs, list) and raw_txs:
        for i, t in enumerate(raw_txs):
            if not isinstance(t, dict) or not t.get("ticker"):
                continue
            tx_type = str(t.get("tx_type") or t.get("type") or "BUY").upper()
            if tx_type == "MIGRATION":
                continue
            dt = parse_date_safe(t.get("tx_date") or t.get("date")) or date.today()
            dt_str = dt.strftime("%Y-%m-%d")
            ticker = str(t["ticker"]).strip().upper()
            shares = float(t.get("shares", 0.0) or 0.0)
            amount_eur = float(t.get("amount_eur", 0.0) or 0.0)
            isin = str(t.get("isin", "")).strip().upper()
            tx_hash = t.get("tx_hash") or make_tx_hash(dt_str, isin, ticker, tx_type, shares, amount_eur, seq=i)
            tx_to_insert.append({
                "tx_hash": tx_hash,
                "tx_date": dt_str,
                "isin": isin,
                "ticker": ticker,
                "tx_type": tx_type,
                "asset_class": str(t.get("asset_class", "STOCK")),
                "shares": shares,
                "price_eur": float(t.get("price_eur", 0.0) or (amount_eur / abs(shares) if abs(shares) > 1e-9 else 0.0)),
                "amount_eur": amount_eur,
                "fee_eur": float(t.get("fee_eur", 0.0) or 0.0),
                "tax_eur": float(t.get("tax_eur", 0.0) or 0.0),
                "source": str(t.get("source", "backup")),
            })
    elif isinstance(data.get("portfolio"), list):
        for i, p in enumerate(data["portfolio"]):
            if not isinstance(p, dict) or not p.get("ticker"):
                continue
            amt = float(p.get("amount", 0.0) or 0.0)
            if amt <= 1e-6:
                continue
            dt = parse_date_safe(p.get("buy_date")) or date.today()
            dt_str = dt.strftime("%Y-%m-%d")
            ticker = str(p["ticker"]).strip().upper()
            inleg = float(p.get("net_inleg", 0.0) or 0.0)
            a_cls = "FUND" if p.get("class") == "FUND" else "STOCK"
            tx_to_insert.append({
                "tx_hash": make_tx_hash(dt_str, "", ticker, "BUY", amt, max(0.0, inleg), seq=i),
                "tx_date": dt_str,
                "isin": "",
                "ticker": ticker,
                "tx_type": "BUY",
                "asset_class": a_cls,
                "shares": amt,
                "price_eur": max(0.0, inleg) / amt if amt > 0 else 0.0,
                "amount_eur": max(0.0, inleg),
                "fee_eur": 0.0,
                "tax_eur": 0.0,
                "source": "legacy_migration",
            })

    if tx_to_insert:
        if conn is not None:
            if replace_tx:
                conn.execute("DELETE FROM transactions")
            for tx in tx_to_insert:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO transactions
                    (tx_hash, tx_date, isin, ticker, tx_type, asset_class, shares, price_eur, amount_eur, fee_eur, tax_eur, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tx["tx_hash"], tx["tx_date"], tx["isin"], tx["ticker"], tx["tx_type"],
                        tx["asset_class"], tx["shares"], tx["price_eur"], tx["amount_eur"],
                        tx["fee_eur"], tx["tax_eur"], tx["source"],
                    ),
                )
            conn.commit()
        else:
            upsert_transactions(tx_to_insert, replace_all=replace_tx)
