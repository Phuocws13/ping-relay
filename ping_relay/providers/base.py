from __future__ import annotations

from abc import ABC, abstractmethod
from ..models import LocationReport


class LocationProvider(ABC):
    """Adapter contract: every source returns a normalized LocationReport."""

    @abstractmethod
    def get_location(self) -> LocationReport:
        raise NotImplementedError

    def refresh(self) -> LocationReport:
        """Read the newest report available from this provider.

        Providers that can actively refresh their upstream source may override this.
        The JSON bridge re-reads its file each time, so the default is sufficient.
        """
        return self.get_location()
