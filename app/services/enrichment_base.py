from abc import ABC, abstractmethod

from app.schemas import MobileEnrichmentResultDTO, VerificationResultDTO

# İleride eklenecek servisler için arayüz

class EmailVerifierProvider(ABC):
    @abstractmethod
    def verify(self, email: str) -> VerificationResultDTO:
        raise NotImplementedError


class EmailFinderProvider(ABC):
    @abstractmethod
    def find_email(self, full_name: str, domain: str) -> VerificationResultDTO | None:
        raise NotImplementedError


class MobileEnricherProvider(ABC):
    @abstractmethod
    def find_mobile(
        self, full_name: str, domain: str, country_code: str | None = None
    ) -> MobileEnrichmentResultDTO | None:
        raise NotImplementedError
