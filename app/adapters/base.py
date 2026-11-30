"""Delivery adapter contract and result type."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class DeliveryResult:
    success: bool
    status: str  # "sent" | "failed"
    message: str = ""
    attempts: int = 1
    retryable: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


class EmailDeliveryAdapter(ABC):
    """Synchronous transport boundary used by the campaign worker."""

    name: str = "base"

    @abstractmethod
    def send(
        self,
        recipient_email: str,
        subject: str,
        body: str,
        cv_bytes: bytes,
        cv_filename: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DeliveryResult:
        """Deliver one rendered email with the CV attached."""

    def verify(self) -> Tuple[bool, str]:
        return True, ""

    def close(self) -> None:
        return None
