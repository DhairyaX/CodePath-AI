"""Semantic code search service combining Gemini query embeddings and MongoDB Vector Search."""

from app.core.config import Settings
from app.core.exceptions import InvalidSearchQueryError
from app.schemas.semantic import SemanticSearchResponse
from app.services.embedding_service import GeminiEmbeddingService
from app.services.inventory_service import RepositoryInventoryService
from app.services.vector_store_service import MongoVectorStoreService


class SemanticSearchService:
    """Executes repository-scoped natural-language semantic search."""

    def __init__(
        self,
        settings: Settings,
        *,
        inventory_service: RepositoryInventoryService | None = None,
        embedding_service: GeminiEmbeddingService | None = None,
        vector_store: MongoVectorStoreService | None = None,
    ) -> None:
        self._settings = settings
        self._inventory_service = inventory_service or RepositoryInventoryService(settings=settings)
        self._embedding_service = embedding_service or GeminiEmbeddingService(settings=settings)
        self._vector_store = vector_store or MongoVectorStoreService(settings=settings)

    def search(
        self,
        repository_id: str,
        *,
        query: str,
        top_k: int | None = None,
    ) -> SemanticSearchResponse:
        """Embed query and retrieve the top-k semantically similar chunks for repository_id."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)

        cleaned_query = query.strip() if isinstance(query, str) else ""
        if not cleaned_query:
            raise InvalidSearchQueryError("Search query must not be empty.")

        resolved_top_k = top_k if top_k is not None else self._settings.DEFAULT_SEARCH_TOP_K
        if resolved_top_k < 1 or resolved_top_k > self._settings.MAX_SEARCH_TOP_K:
            raise InvalidSearchQueryError(
                f"top_k must be between 1 and {self._settings.MAX_SEARCH_TOP_K}."
            )

        self._embedding_service.validate_configuration()
        self._vector_store.validate_configuration()

        query_vector = self._embedding_service.embed_query(cleaned_query)
        results = self._vector_store.vector_search(
            repository_id=inventory.repository.id,
            query_vector=query_vector,
            top_k=resolved_top_k,
        )

        message = (
            "No matching code chunks found for this query in the indexed repository."
            if not results
            else None
        )
        return SemanticSearchResponse(
            repository_id=inventory.repository.id,
            query=cleaned_query,
            top_k=resolved_top_k,
            results=results,
            total_results=len(results),
            message=message,
        )
