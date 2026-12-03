"""Abstract base contract for PDAL toolbox tools."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar, Dict, List, Union


class BaseTool(ABC):
    """Base contract implemented by all registered processing tools."""

    name: ClassVar[str]
    group: ClassVar[str]
    description: ClassVar[str] = "No description available for this tool."
    supports_batch: ClassVar[bool] = True

    @abstractmethod
    def get_default_params(self) -> Dict[str, Any]:
        """Return default parameter definitions for the tool dialog."""

    @abstractmethod
    def build_config(
        self, params: Dict[str, Any]
    ) -> Union[Dict[str, Any], List[Dict[str, Any]]]:
        """Build one or more PDAL pipeline stage dictionaries from user parameters."""
