from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

type Ttl = Annotated[int, Field(ge=1, le=86400)]


class CatalogueSettings(BaseModel):
    """Bound Redis retention, refresh leases and waiting time for public reads."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    category_ttl: Ttl = 60
    collection_ttl: Ttl = 60
    list_ttl: Ttl = 60
    detail_ttl: Ttl = 60
    lease_ms: int = Field(default=5000, ge=100, le=30000)
    wait_ms: int = Field(default=2000, ge=0, le=10000)
