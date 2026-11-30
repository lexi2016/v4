"""HTTP date and version boundary for the common publication reader."""
from fastapi import HTTPException

from v4_core.contracts.publication import trade_date
from v4_core.read_models.vertical import VerticalReads


def request_day(value: str) -> str:
    try:
        return trade_date(value)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def publication_reads(index, day: str, publication_id: str | None = None) -> VerticalReads | None:
    day = request_day(day)
    if index is not None and index.owns(day):
        try:
            return VerticalReads(index.resolve(day, publication_id=publication_id))
        except KeyError as error:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from error
    if publication_id:
        raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
    return None
