"""Query helper utilities."""

from typing import Any, Dict, Optional

import logging

logger = logging.getLogger(__name__)


def apply_sort(query, model, sort_by: str | None, sort_order: str,
               extra_columns: Optional[Dict[str, Any]] = None) -> Any:
    """Apply a sort to a SQLAlchemy query if column is allowed.

    Args:
        query: SQLAlchemy query object.
        model: SQLAlchemy model class.
        sort_by: Column name to sort by (must exist on model).
        sort_order: 'asc' or 'desc'.

    Returns:
        Sorted query (original query if sort_by is invalid).
    """
    if not sort_by:
        return query
    sort_by = str(sort_by).strip()
    extra_columns = extra_columns or {}
    allowed = {col.name for col in model.__table__.columns} | set(extra_columns.keys())
    if sort_by not in allowed:
        logger.warning("{bold}ApplySort{reset} Unknown sort column {cyan}%s{reset} for %s; ignoring",
                       sort_by, getattr(model, "__name__", model))
        return query
    if sort_by in extra_columns:
        column = extra_columns[sort_by]
    else:
        column = getattr(model, sort_by)
    order = (sort_order or "").strip().lower()
    if order == "desc":
        return query.order_by(column.desc())
    if order not in ("", "asc"):
        logger.warning("{bold}ApplySort{reset} Unknown sort order {cyan}%s{reset}; defaulting to asc", sort_order)
    return query.order_by(column.asc())
