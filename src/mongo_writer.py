"""
MongoDB writer - Upsert daily summaries with validation
"""

import logging
import time
from typing import Dict, List
import pandas as pd
from pymongo import ASCENDING, DESCENDING, ReplaceOne
from pymongo.errors import BulkWriteError
from src.models import document_from_row
from src.utils import get_mongo_client


def upsert_summaries(
    df: pd.DataFrame,
    db_name: str,
    target_collection: str,
) -> Dict:
    """
    Upsert daily summaries to MongoDB.

    The caller is expected to pass a DataFrame already filtered to the target
    date (see pipeline.run_pipeline). This writer simply persists what it is given.

    Args:
        df: DataFrame containing only the target-date rows to persist
        db_name: Database name
        target_collection: Target collection name

    Returns:
        Dictionary with operation results
    """
    start_time = time.time()

    if df.empty:
        logging.warning("Empty DataFrame provided to upsert_summaries")
        return {"upserted": 0, "errors": 0}

    df_latest = df

    logging.info(
        f"Upserting {len(df_latest)} summaries to {db_name}.{target_collection}"
    )

    # Connect to MongoDB
    stage_start = time.time()
    client = get_mongo_client()
    db = client[db_name]
    collection = db[target_collection]
    logging.info(f"MongoDB connection: {time.time() - stage_start:.2f}s")

    # Create indexes if they don't exist
    stage_start = time.time()
    _create_indexes(collection)
    logging.info(f"Index creation/check: {time.time() - stage_start:.2f}s")

    # Convert DataFrame rows to documents
    stage_start = time.time()
    documents = _prepare_documents(df_latest)
    logging.info(
        f"Document preparation: {time.time() - stage_start:.2f}s - {len(documents)} documents"
    )

    # Insert documents
    stage_start = time.time()
    result = _upsert_documents(collection, documents)
    logging.info(f"Document insert: {time.time() - stage_start:.2f}s")

    client.close()

    total_time = time.time() - start_time
    logging.info(f"Upserted {result['upserted']} documents, {result['errors']} errors")
    logging.info(
        f"Total upsert_summaries time: {total_time:.2f}s ({total_time / 60:.2f} minutes)"
    )

    return result


SUMMARY_KEY_INDEX = "ticker_1_exchange_1_date_-1"


def _ensure_unique_summary_index(collection, existing_indexes):
    """One document per ticker, exchange, and date. Raise if that cannot be guaranteed."""
    keys = [("ticker", ASCENDING), ("exchange", ASCENDING), ("date", DESCENDING)]
    current = existing_indexes.get(SUMMARY_KEY_INDEX)
    if current and current.get("unique"):
        return
    try:
        if current:
            logging.info(
                "Replacing non-unique index %s with a unique index", SUMMARY_KEY_INDEX
            )
            collection.drop_index(SUMMARY_KEY_INDEX)
        collection.create_index(keys, name=SUMMARY_KEY_INDEX, unique=True)
        logging.info("Created unique index: %s", SUMMARY_KEY_INDEX)
    except Exception as exc:
        logging.error(
            "Failed to create unique index %s: %s: %s",
            SUMMARY_KEY_INDEX,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        raise


def _create_indexes(collection):
    """Create required indexes if they don't exist"""
    existing_indexes = collection.index_information()
    _ensure_unique_summary_index(collection, existing_indexes)
    try:
        # Index 1: {exchange:1, exchange_sector:1, date:-1, ticker:1}
        if "exchange_1_exchange_sector_1_date_-1_ticker_1" not in existing_indexes:
            collection.create_index(
                [
                    ("exchange", ASCENDING),
                    ("exchange_sector", ASCENDING),
                    ("date", DESCENDING),
                    ("ticker", ASCENDING),
                ],
                name="exchange_1_exchange_sector_1_date_-1_ticker_1",
            )
            logging.info("Created index: exchange_1_exchange_sector_1_date_-1_ticker_1")

        # Index 3: {exchange:1, date:-1}
        if "exchange_1_date_-1" not in existing_indexes:
            collection.create_index(
                [("exchange", ASCENDING), ("date", DESCENDING)],
                name="exchange_1_date_-1",
            )
            logging.info("Created index: exchange_1_date_-1")

    except Exception as e:
        logging.warning(f"Error creating indexes: {e}")


def _prepare_documents(df: pd.DataFrame) -> List[Dict]:
    """
    Prepare documents from DataFrame

    Args:
        df: DataFrame with summary data

    Returns:
        List of validated documents
    """
    documents = []
    for row in df.to_dict("records"):
        try:
            documents.append(document_from_row(row))
        except Exception as e:
            logging.error(f"Error preparing document for {row.get('ticker')}: {e}")
            continue
    return documents


def _summary_key(doc: Dict):
    return doc.get("ticker"), doc.get("exchange"), doc.get("date")


def _written_count(upserted, matched) -> int:
    return (upserted or 0) + (matched or 0)


def _upsert_documents(collection, documents: List[Dict]) -> Dict:
    """
    Replace one document per ticker, exchange, and date.

    A rerun or a retry overwrites that key instead of inserting another copy.
    """
    total_docs = len(documents)
    batch_size = 1500  # Use 1.5k batch size (safe between 1k-2k)
    upserted_count = 0
    error_count = 0

    for i in range(0, total_docs, batch_size):
        batch = documents[i : i + batch_size]
        batch_num = (i // batch_size) + 1
        total_batches = (total_docs + batch_size - 1) // batch_size
        operations = []
        for doc in batch:
            ticker, exchange, date = _summary_key(doc)
            if ticker is None or exchange is None or date is None:
                error_count += 1
                logging.error(
                    "Skipping summary missing ticker, exchange, or date: "
                    "ticker=%s exchange=%s",
                    ticker,
                    exchange,
                )
                continue
            operations.append(
                ReplaceOne(
                    {"ticker": ticker, "exchange": exchange, "date": date},
                    doc,
                    upsert=True,
                )
            )
        if not operations:
            continue

        try:
            result = collection.bulk_write(operations, ordered=False)
            written = _written_count(result.upserted_count, result.matched_count)
            upserted_count += written
            logging.info(
                f"Batch {batch_num}/{total_batches}: Upserted {written}/{len(operations)} documents"
            )
        except BulkWriteError as exc:
            details = exc.details or {}
            written = _written_count(details.get("nUpserted"), details.get("nMatched"))
            failed = len(details.get("writeErrors") or []) or (
                len(operations) - written
            )
            upserted_count += written
            error_count += failed
            logging.error(
                "bulk_write batch %s/%s failed: %s: %s; written=%s failed=%s",
                batch_num,
                total_batches,
                type(exc).__name__,
                exc,
                written,
                failed,
                exc_info=True,
            )
        except Exception as exc:
            error_count += len(operations)
            logging.error(
                "bulk_write batch %s/%s failed: %s: %s",
                batch_num,
                total_batches,
                type(exc).__name__,
                exc,
                exc_info=True,
            )

    return {
        "upserted": upserted_count,
        "errors": error_count,
        "total": len(documents),
    }
