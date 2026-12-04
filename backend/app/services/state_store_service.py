"""MongoDB state persistence service protecting Phase 1-3 JSON artifacts from ephemeral disks."""

from datetime import datetime, timezone
from typing import Any

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from app.core.config import Settings
from app.core.logging import get_logger
from app.schemas.ast_analysis import RepositoryAnalysisResponse
from app.schemas.graph import RepositoryGraphResponse
from app.schemas.repository import RepositoryInventoryResponse

logger = get_logger(__name__)


class MongoStateStoreService:
    """Persists and restores repository manifests, AST reports, and dependency graphs in MongoDB."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: MongoClient | None = None,
        db: Any | None = None,
        enabled: bool = True,
    ) -> None:
        self._settings = settings
        self._client = client
        self._db = db
        self._enabled = enabled
        self._indexes_ensured = False

    def is_enabled(self) -> bool:
        """Return True when MongoDB state persistence is configured and enabled."""
        if not self._enabled:
            return False
        if self._db is not None or self._client is not None:
            return True
        return (
            self._settings.MONGODB_URI is not None
            and bool(self._settings.MONGODB_URI.get_secret_value().strip())
        )

    def _get_db(self) -> Any | None:
        if not self.is_enabled():
            return None
        if self._db is not None:
            return self._db

        if self._client is None:
            uri = self._settings.MONGODB_URI.get_secret_value().strip()  # type: ignore[union-attr]
            try:
                self._client = MongoClient(
                    uri,
                    serverSelectionTimeoutMS=3000,
                    connectTimeoutMS=3000,
                )
            except PyMongoError as exc:
                logger.warning("MongoDB state store client init failed: %s", type(exc).__name__)
                return None

        self._db = self._client[self._settings.MONGODB_DATABASE]
        if not self._indexes_ensured:
            try:
                self._db[self._settings.MONGODB_REPOSITORIES_COLLECTION].create_index(
                    "repository_id", unique=True, name="idx_state_repo_id"
                )
                self._db[self._settings.MONGODB_AST_COLLECTION].create_index(
                    "repository_id", unique=True, name="idx_state_ast_repo_id"
                )
                self._db[self._settings.MONGODB_GRAPHS_COLLECTION].create_index(
                    "repository_id", unique=True, name="idx_state_graph_repo_id"
                )
                self._indexes_ensured = True
            except PyMongoError as exc:
                logger.warning("MongoDB state store index setup skipped: %s", type(exc).__name__)
        return self._db

    def save_manifest(self, inventory: RepositoryInventoryResponse) -> None:
        """Upsert a repository inventory manifest into MongoDB `repositories`."""
        db = self._get_db()
        if db is None:
            return
        try:
            col = db[self._settings.MONGODB_REPOSITORIES_COLLECTION]
            now = datetime.now(timezone.utc)
            doc = {
                "repository_id": inventory.repository.id,
                "repo_name": inventory.repository.name,
                "owner": inventory.repository.owner,
                "github_url": inventory.repository.url,
                "total_python_files": inventory.statistics.python_files,
                "status": inventory.ingestion_status,
                "created_at": inventory.repository.ingested_at,
                "updated_at": now,
                "manifest": inventory.model_dump(mode="json"),
            }
            col.replace_one({"repository_id": inventory.repository.id}, doc, upsert=True)
        except PyMongoError as exc:
            logger.warning("Failed persisting manifest to MongoDB: %s", type(exc).__name__)

    def load_manifest(self, repository_id: str) -> RepositoryInventoryResponse | None:
        """Load a repository manifest from MongoDB if missing from local disk."""
        db = self._get_db()
        if db is None:
            return None
        try:
            col = db[self._settings.MONGODB_REPOSITORIES_COLLECTION]
            doc = col.find_one({"repository_id": repository_id}, {"_id": 0, "manifest": 1})
            if doc and "manifest" in doc:
                return RepositoryInventoryResponse.model_validate(doc["manifest"])
        except (PyMongoError, Exception) as exc:
            logger.warning("Failed restoring manifest from MongoDB: %s", type(exc).__name__)
        return None

    def save_ast_report(self, report: RepositoryAnalysisResponse) -> None:
        """Upsert an AST analysis report into MongoDB `ast_reports`."""
        db = self._get_db()
        if db is None:
            return
        try:
            col = db[self._settings.MONGODB_AST_COLLECTION]
            doc = {
                "repository_id": report.repository_id,
                "updated_at": datetime.now(timezone.utc),
                "report": report.model_dump(mode="json"),
            }
            col.replace_one({"repository_id": report.repository_id}, doc, upsert=True)
        except PyMongoError as exc:
            logger.warning("Failed persisting AST report to MongoDB: %s", type(exc).__name__)

    def load_ast_report(self, repository_id: str) -> RepositoryAnalysisResponse | None:
        """Load an AST analysis report from MongoDB if missing from local disk."""
        db = self._get_db()
        if db is None:
            return None
        try:
            col = db[self._settings.MONGODB_AST_COLLECTION]
            doc = col.find_one({"repository_id": repository_id}, {"_id": 0, "report": 1})
            if doc and "report" in doc:
                return RepositoryAnalysisResponse.model_validate(doc["report"])
        except (PyMongoError, Exception) as exc:
            logger.warning("Failed restoring AST report from MongoDB: %s", type(exc).__name__)
        return None

    def save_dependency_graph(self, graph: RepositoryGraphResponse) -> None:
        """Upsert a dependency graph JSON into MongoDB `dependency_graphs`."""
        db = self._get_db()
        if db is None:
            return
        try:
            col = db[self._settings.MONGODB_GRAPHS_COLLECTION]
            doc = {
                "repository_id": graph.repository_id,
                "updated_at": datetime.now(timezone.utc),
                "graph": graph.model_dump(mode="json"),
            }
            col.replace_one({"repository_id": graph.repository_id}, doc, upsert=True)
        except PyMongoError as exc:
            logger.warning("Failed persisting dependency graph to MongoDB: %s", type(exc).__name__)

    def load_dependency_graph(self, repository_id: str) -> RepositoryGraphResponse | None:
        """Load a dependency graph from MongoDB if missing from local disk."""
        db = self._get_db()
        if db is None:
            return None
        try:
            col = db[self._settings.MONGODB_GRAPHS_COLLECTION]
            doc = col.find_one({"repository_id": repository_id}, {"_id": 0, "graph": 1})
            if doc and "graph" in doc:
                return RepositoryGraphResponse.model_validate(doc["graph"])
        except (PyMongoError, Exception) as exc:
            logger.warning("Failed restoring dependency graph from MongoDB: %s", type(exc).__name__)
        return None

    def list_repositories(self) -> list[dict[str, Any]]:
        """List all repository records persisted in MongoDB `repositories`."""
        db = self._get_db()
        if db is None:
            return []
        try:
            col = db[self._settings.MONGODB_REPOSITORIES_COLLECTION]
            projection = {
                "_id": 0,
                "repository_id": 1,
                "repo_name": 1,
                "owner": 1,
                "github_url": 1,
                "total_python_files": 1,
                "status": 1,
                "created_at": 1,
            }
            cursor = col.find({}, projection).sort("created_at", -1)
            return list(cursor)
        except PyMongoError as exc:
            logger.warning("Failed listing repositories from MongoDB: %s", type(exc).__name__)
            return []

    def get_artifact_flags(self, repository_id: str) -> dict[str, bool]:
        """Check whether AST, graph, and chunk artifacts exist in MongoDB for repository_id."""
        db = self._get_db()
        if db is None:
            return {
                "has_ast_analysis": False,
                "has_dependency_graph": False,
                "has_semantic_index": False,
            }
        try:
            has_ast = (
                db[self._settings.MONGODB_AST_COLLECTION].count_documents(
                    {"repository_id": repository_id}, limit=1
                )
                > 0
            )
            has_graph = (
                db[self._settings.MONGODB_GRAPHS_COLLECTION].count_documents(
                    {"repository_id": repository_id}, limit=1
                )
                > 0
            )
            has_chunks = (
                db[self._settings.MONGODB_COLLECTION].count_documents(
                    {"repository_id": repository_id}, limit=1
                )
                > 0
            )
            return {
                "has_ast_analysis": has_ast,
                "has_dependency_graph": has_graph,
                "has_semantic_index": has_chunks,
            }
        except PyMongoError:
            return {
                "has_ast_analysis": False,
                "has_dependency_graph": False,
                "has_semantic_index": False,
            }
