import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.sql.elements import ColumnElement


def search_vector(*columns: ColumnElement[str]) -> ColumnElement[TSVECTOR]:
    """Build an indexable vector from non-null public text columns."""
    document = columns[0]
    for column in columns[1:]:
        document = document + sa.text("' '") + column
    return sa.func.to_tsvector(sa.text("'simple'::regconfig"), document)
