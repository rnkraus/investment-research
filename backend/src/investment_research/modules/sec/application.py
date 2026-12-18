"""Read-only issuer discovery for future API and MCP adapters."""

from investment_research.modules.sec import SecMetadataReader
from investment_research.modules.sec.contracts import (
    SecCompany,
    SecCompanyPage,
    SecCompanyQuery,
    SecResolution,
)
from investment_research.modules.sec.directory import group_listings, parse_company_directory
from investment_research.modules.sec.lookup import resolve_company, search_companies


class SecCompanyService:
    """Search public metadata only. The reader owns snapshot freshness and admission."""

    def __init__(self, reader: SecMetadataReader) -> None:
        self._reader = reader

    def _companies(self) -> tuple[SecCompany, ...]:
        return group_listings(parse_company_directory(self._reader.company_tickers()))

    def search_companies(self, query: SecCompanyQuery) -> SecCompanyPage:
        return search_companies(self._companies(), query)

    def resolve_company(self, query: SecCompanyQuery) -> SecResolution:
        return resolve_company(self._companies(), query)
