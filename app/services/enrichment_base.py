from abc import ABC, abstractmethod

from app.schemas import MobileEnrichmentResultDTO, VerificationResultDTO


class EmailVerifierProvider(ABC):
    @abstractmethod
    async def verify(self, email: str) -> VerificationResultDTO:
        raise NotImplementedError


class EmailFinderProvider(ABC):
    @abstractmethod
    async def find_email(self, full_name: str, domain: str) -> VerificationResultDTO | None:
        raise NotImplementedError


class MobileEnricherProvider(ABC):
    @abstractmethod
    async def find_mobile(
        self, full_name: str, domain: str, country_code: str | None = None
    ) -> MobileEnrichmentResultDTO | None:
        raise NotImplementedError