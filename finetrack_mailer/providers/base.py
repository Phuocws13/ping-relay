from __future__ import annotations

from abc import ABC, abstractmethod
from ..models import LocationReport


class LocationProvider(ABC):
    """Adapter contract: every source returns a normalized LocationReport."""

    @abstractmethod
    def get_location(self) -> LocationReport:
        raise NotImplementedError
