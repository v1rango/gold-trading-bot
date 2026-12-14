"""
MongoDB Atlas persistence backend for scanner state and signal/dashboard history.
Activated automatically whenever MONGODB_URI is configured; gracefully no-ops otherwise.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger("mongo_store")

_MONGO_CRED_RE = re.compile(r"mongodb(?:\+srv)?://[^@\s]+@")
_CLIENT_CACHE: Dict[str, Any] = {}


def _mask_mongo_err(exc: Any) -> str:
    return _MONGO_CRED_RE.sub("mongodb+srv://[REDACTED]@", str(exc))


def get_mongo_uri() -> str:
    return os.getenv("MONGODB_URI", "").strip()


def get_mongo_db_name() -> str:
    return os.getenv("MONGODB_DB_NAME", "trading_bot").strip() or "trading_bot"


def get_indices_mongo_db_name() -> str:
    return os.getenv("INDICES_MONGODB_DB_NAME", "indices_bot").strip() or "indices_bot"


def is_mongo_enabled() -> bool:
    return bool(get_mongo_uri())


def _get_client():
    uri = get_mongo_uri()
    if not uri:
        return None
    try:
        from pymongo import MongoClient
    except ImportError as e:
        logger.warning(f"pymongo is not installed; falling back to local JSON: {e}")
        return None

    client = _CLIENT_CACHE.get(uri)
    if client is None:
        client = MongoClient(
            uri,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            socketTimeoutMS=10000,
        )
        _CLIENT_CACHE[uri] = client
    return client


def _get_db():
    client = _get_client()
    return client[get_mongo_db_name()] if client is not None else None


def _clear_false_sleep_20261208(db) -> None:
    """One-time fix clearing false 2026-12-08 sleep stamp caused by delayed morning cron."""
    try:
        if db["dashboard_meta"].find_one({"_id": "cleanup_false_sleep_20261208_v1"}):
            return
        res = db["bot_state"].update_many(
            {"data.last_sleep_session": "2026-12-08"},
            {"$set": {"data.last_sleep_session": "", "data.last_sleep_date": ""}},
        )
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["dashboard_meta"].update_one(
            {"_id": "cleanup_false_sleep_20261208_v1"},
            {
                "$set": {
                    "done": True,
                    "modified": int(getattr(res, "modified_count", 0)),
                    "cleaned_at_utc": now_iso,
                }
            },
            upsert=True,
        )
        logger.info(f"Cleared false 2026-12-08 sleep stamp (modified={getattr(res, 'modified_count', 0)}).")
    except Exception as e:
        logger.warning(f"False sleep stamp cleanup warning: {_mask_mongo_err(e)}")


def mongo_load_state(state_key: str) -> Optional[Dict[str, Any]]:
    """Load state dict by key (e.g. 'state_eurusd.json') from MongoDB, or None if missing/unavailable."""
    db = _get_db()
    if db is None:
        return None
    try:
        _clear_false_sleep_20261208(db)
        doc = db["bot_state"].find_one({"_id": state_key})
        if doc and isinstance(doc.get("data"), dict):
            return dict(doc["data"])
        return None
    except Exception as e:
        logger.warning(f"MongoDB load_state({state_key}) failed: {_mask_mongo_err(e)}")
        return None


def mongo_save_state(state_key: str, state: Dict[str, Any]) -> bool:
    """Persist state dict by key to MongoDB."""
    db = _get_db()
    if db is None:
        return False
    try:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["bot_state"].update_one(
            {"_id": state_key},
            {"$set": {"data": state, "updated_at_utc": now_iso}},
            upsert=True,
        )
        return True
    except Exception as e:
        logger.warning(f"MongoDB save_state({state_key}) failed: {_mask_mongo_err(e)}")
        return False


LAUNCH_CUTOFF_UTC = "2026-12-06T20:30:00Z"  # 2026-12-07 00:00 Asia/Tehran


def _purge_retired_eurusd_5m(db) -> None:
    """One-time idempotent cleanup removing retired EUR/USD 5M VWAP history from MongoDB."""
    try:
        if db["dashboard_meta"].find_one({"_id": "cleanup_retired_eurusd_5m_v1"}):
            return
        res = db["signals"].delete_many(
            {
                "symbol": "EUR/USD",
                "$or": [
                    {"timeframe": {"$regex": r"5M", "$options": "i"}},
                    {"strategy_name": {"$regex": r"(5M|VWAP)", "$options": "i"}},
                ],
            }
        )
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["dashboard_meta"].update_one(
            {"_id": "cleanup_retired_eurusd_5m_v1"},
            {
                "$set": {
                    "done": True,
                    "deleted_signals": int(getattr(res, "deleted_count", 0)),
                    "cleaned_at_utc": now_iso,
                }
            },
            upsert=True,
        )
        logger.info(
            f"Purged retired EUR/USD 5M MongoDB records (deleted={getattr(res, 'deleted_count', 0)})."
        )
    except Exception as e:
        logger.warning(f"EUR/USD 5M MongoDB cleanup warning: {_mask_mongo_err(e)}")


def _purge_pre_launch_signals(db) -> None:
    """One-time idempotent cleanup removing pre-2026-12-07 (Tehran) test signals from MongoDB."""
    try:
        if db["dashboard_meta"].find_one({"_id": "cleanup_pre_launch_20261207_v1"}):
            return
        res_main = db["signals"].delete_many({"timestamp_utc": {"$lt": LAUNCH_CUTOFF_UTC}})
        res_gbp = db["gbpusd_signals"].delete_many({"timestamp_utc": {"$lt": LAUNCH_CUTOFF_UTC}})
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["dashboard_meta"].update_one(
            {"_id": "cleanup_pre_launch_20261207_v1"},
            {
                "$set": {
                    "done": True,
                    "cutoff_utc": LAUNCH_CUTOFF_UTC,
                    "deleted_signals": int(getattr(res_main, "deleted_count", 0)),
                    "deleted_gbpusd": int(getattr(res_gbp, "deleted_count", 0)),
                    "cleaned_at_utc": now_iso,
                }
            },
            upsert=True,
        )
        logger.info(
            f"Purged pre-launch MongoDB signals (< {LAUNCH_CUTOFF_UTC}): "
            f"main={getattr(res_main, 'deleted_count', 0)}, gbp={getattr(res_gbp, 'deleted_count', 0)}."
        )
    except Exception as e:
        logger.warning(f"Pre-launch MongoDB cleanup warning: {_mask_mongo_err(e)}")


def _upsert_collection(db, coll_name: str, items: List[dict]) -> None:
    from pymongo import UpdateOne

    ops = []
    for s in items:
        if not isinstance(s, dict):
            continue
        sid = s.get("id") or f"{s.get('symbol', 'XAU/USD')}_{s.get('signal_num', '')}_{s.get('timestamp_utc', '')}"
        doc = {k: v for k, v in s.items() if k != "_id"}
        doc["id"] = sid
        ops.append(UpdateOne({"_id": sid}, {"$set": doc}, upsert=True))
    if ops:
        db[coll_name].bulk_write(ops, ordered=False)


def mongo_load_collection(coll_name: str, max_docs: int = 200) -> Optional[List[dict]]:
    """Load sorted signal/record documents from an isolated MongoDB collection, or None if unavailable."""
    db = _get_db()
    if db is None:
        return None
    try:
        return list(
            db[coll_name]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_docs)
        )
    except Exception as e:
        logger.warning(f"MongoDB load_collection({coll_name}) failed: {_mask_mongo_err(e)}")
        return None


def mongo_save_collection(coll_name: str, items: List[dict]) -> bool:
    """Upsert signal/record documents into an isolated MongoDB collection."""
    db = _get_db()
    if db is None:
        return False
    try:
        _upsert_collection(db, coll_name, items or [])
        return True
    except Exception as e:
        logger.warning(f"MongoDB save_collection({coll_name}) failed: {_mask_mongo_err(e)}")
        return False


def mongo_update_market_snapshot(market_key: str, market_snapshot: Dict[str, Any]) -> bool:
    """Update a single market snapshot key inside dashboard_meta.latest without clobbering siblings."""
    db = _get_db()
    if db is None:
        return False
    try:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db["dashboard_meta"].update_one(
            {"_id": "latest"},
            {"$set": {market_key: market_snapshot, "synced_at_utc": now_iso}},
            upsert=True,
        )
        return True
    except Exception as e:
        logger.warning(f"MongoDB update_market_snapshot({market_key}) failed: {_mask_mongo_err(e)}")
        return False


def mongo_load_history(max_signals: int = 500) -> Optional[Dict[str, Any]]:
    """
    Load primary, GBP/USD, BTC/USD, and AI signals + dashboard metadata from MongoDB.
    Returns None if MongoDB is unavailable or completely empty (so caller can seed from local cache).
    """
    db = _get_db()
    if db is None:
        return None
    try:
        _purge_retired_eurusd_5m(db)
        _purge_pre_launch_signals(db)
        sig_docs = list(
            db["signals"]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_signals)
        )
        gbp_docs = list(
            db["gbpusd_signals"]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_signals)
        )
        btc_docs = list(
            db["btcusd_signals"]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_signals)
        )
        xau_docs = list(
            db["xauusd_signals"]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_signals)
        )
        ai_docs = list(
            db["ai_signals"]
            .find({}, {"_id": 0})
            .sort([("timestamp_utc", -1), ("signal_num", -1)])
            .limit(max_signals)
        )
        meta = db["dashboard_meta"].find_one({"_id": "latest"}) or {}
        if not sig_docs and not gbp_docs and not btc_docs and not xau_docs and not ai_docs and not meta:
            return None
        return {
            "signals": sig_docs,
            "gbpusd_signals": gbp_docs,
            "btcusd_signals": btc_docs,
            "xauusd_signals": xau_docs,
            "ai_signals": ai_docs,
            "news": meta.get("news", []) if isinstance(meta.get("news"), list) else [],
            "news_updated_utc": meta.get("news_updated_utc", ""),
            "updated_at_tehran": meta.get("updated_at_tehran", ""),
            "market": meta.get("market", {}) if isinstance(meta.get("market"), dict) else {},
            "gbpusd_market": meta.get("gbpusd_market", {}) if isinstance(meta.get("gbpusd_market"), dict) else {},
            "btcusd_market": meta.get("btcusd_market", {}) if isinstance(meta.get("btcusd_market"), dict) else {},
            "xauusd_market": meta.get("xauusd_market", {}) if isinstance(meta.get("xauusd_market"), dict) else {},
            "ai_status": meta.get("ai_status", {}) if isinstance(meta.get("ai_status"), dict) else {},
        }
    except Exception as e:
        logger.warning(f"MongoDB load_history failed: {_mask_mongo_err(e)}")
        return None


def mongo_save_history(history: Dict[str, Any]) -> bool:
    """Upsert primary, GBP/USD, BTC/USD, and AI signals into isolated MongoDB collections + metadata."""
    db = _get_db()
    if db is None:
        return False
    try:
        _upsert_collection(db, "signals", history.get("signals", []) or [])
        _upsert_collection(db, "gbpusd_signals", history.get("gbpusd_signals", []) or [])
        if history.get("btcusd_signals"):
            _upsert_collection(db, "btcusd_signals", history.get("btcusd_signals", []) or [])
        if history.get("xauusd_signals"):
            _upsert_collection(db, "xauusd_signals", history.get("xauusd_signals", []) or [])
        if history.get("ai_signals"):
            _upsert_collection(db, "ai_signals", history.get("ai_signals", []) or [])

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta_set: Dict[str, Any] = {
            "news": history.get("news", []),
            "news_updated_utc": history.get("news_updated_utc", ""),
            "updated_at_tehran": history.get("updated_at_tehran", ""),
            "market": history.get("market", {}),
            "gbpusd_market": history.get("gbpusd_market", {}),
            "synced_at_utc": now_iso,
        }
        if history.get("btcusd_market"):
            meta_set["btcusd_market"] = history["btcusd_market"]
        if history.get("xauusd_market"):
            meta_set["xauusd_market"] = history["xauusd_market"]
        db["dashboard_meta"].update_one(
            {"_id": "latest"},
            {"$set": meta_set},
            upsert=True,
        )
        return True
    except Exception as e:
        logger.warning(f"MongoDB save_history failed: {_mask_mongo_err(e)}")
        return False


def mongo_load_indices_snapshot(
    symbols: tuple[str, ...] = ("US30", "BTCUSD"),
    max_signals: int = 80,
) -> Optional[Dict[str, Any]]:
    """Load US30 & BTCUSD signals + cached market snapshots from the indices_bot MongoDB database."""
    client = _get_client()
    if client is None:
        return None
    try:
        db = client[get_indices_mongo_db_name()]
        result: Dict[str, Any] = {
            "us30_signals": [],
            "btcusd_signals": [],
            "us30_market": {},
            "btcusd_market": {},
        }
        key_map = {"US30": "us30", "BTCUSD": "btcusd"}
        for sym in symbols:
            prefix = key_map.get(sym)
            if not prefix:
                continue
            docs = list(
                db["signals"]
                .find({"symbol": sym}, {"_id": 0})
                .sort([("timestamp_utc", -1), ("signal_num", -1)])
                .limit(max_signals)
            )
            result[f"{prefix}_signals"] = docs

        meta = db["dashboard_meta"].find_one({"_id": "latest"}) or {}
        markets = meta.get("markets", {}) if isinstance(meta.get("markets"), dict) else {}
        if isinstance(markets.get("US30"), dict):
            result["us30_market"] = markets["US30"]
        if isinstance(markets.get("BTCUSD"), dict):
            result["btcusd_market"] = markets["BTCUSD"]
        return result
    except Exception as e:
        logger.warning(f"MongoDB load_indices_snapshot failed: {_mask_mongo_err(e)}")
        return None
