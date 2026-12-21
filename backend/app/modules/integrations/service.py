"""Application orchestration for source ingestion and canonical loading."""

from datetime import UTC, datetime
from uuid import UUID

import secrets

from app.core.errors import AppError
from app.modules.auth.models import User, UserRole
from app.modules.integrations.adapter import IntegrationAdapter
from app.modules.integrations.canonical_writer import CanonicalWriteError, CanonicalWriter
from app.modules.integrations.mapper import CanonicalMapper, compute_record_hash
from app.modules.integrations.one_c import (
    InvalidConnectorToken,
    ONE_C_PROVIDER,
    connector_token_digest,
    issue_connector_token,
    parse_connector_token,
)
from app.modules.integrations.repository import IntegrationRepository
from app.modules.integrations.schemas import (
    ConnectionCreateRequest,
    ConnectionListResponse,
    ConnectionResponse,
    IngestionSummaryResponse,
    MappingDefinition,
    MappingIssue,
    MappingProfileListResponse,
    MappingProfileResponse,
    OneCConnectorTokenResponse,
    OneCOperationalBatchRequest,
    OneCOperationalBatchResponse,
    OneCOperationalRecordError,
)
from app.modules.integrations.tabular_adapter import InvalidTabularFile, UnsupportedTabularFile


class IntegrationService:
    def __init__(
        self, repository: IntegrationRepository, canonical_writer: CanonicalWriter
    ) -> None:
        self.repository = repository
        self.canonical_writer = canonical_writer

    async def list_connections(self, user: User) -> ConnectionListResponse:
        self._require_owner(user)
        connections = await self.repository.list_connections(user.tenant_id)
        items = [ConnectionResponse.model_validate(item) for item in connections]
        return ConnectionListResponse(items=items, total=len(items))

    async def create_connection(
        self, user: User, payload: ConnectionCreateRequest
    ) -> ConnectionResponse:
        self._require_owner(user)
        settings = payload.settings
        status = "active"
        if payload.provider == ONE_C_PROVIDER:
            # Never accept 1C credentials from the browser. Only a connector
            # token is issued (rotate_one_c_connector_token); the 1C-side
            # extension authenticates with it directly.
            settings = {
                "mode": "local_push",
            }
            status = "awaiting_setup"
        connection = await self.repository.create_connection(
            tenant_id=user.tenant_id,
            provider=payload.provider,
            name=payload.name,
            settings=settings,
            status=status,
        )
        return ConnectionResponse.model_validate(connection)

    async def rotate_one_c_connector_token(
        self, user: User, connection_id: UUID
    ) -> OneCConnectorTokenResponse:
        self._require_owner(user)
        connection = await self._connection(user.tenant_id, connection_id)
        if connection.provider != ONE_C_PROVIDER:
            raise AppError("INVALID_INTEGRATION_PROVIDER", "This is not a 1C connection", 422)
        token, digest = issue_connector_token(user.tenant_id, connection.id)
        settings = {
            **(connection.settings or {}),
            "mode": "local_push",
            "token_rotated_at": datetime.now(UTC).isoformat(),
        }
        await self.repository.configure_one_c_connector(
            connection, token_digest=digest, settings=settings
        )
        return OneCConnectorTokenResponse(
            connection_id=connection.id,
            token=token,
        )

    async def _connector_connection(self, connector_token: str):
        try:
            parts = parse_connector_token(connector_token)
        except InvalidConnectorToken as exc:
            raise AppError("INVALID_CONNECTOR_TOKEN", "Invalid connector token", 401) from exc
        await self.repository.set_tenant_context(parts.tenant_id)
        connection = await self.repository.get_connection(parts.tenant_id, parts.connection_id)
        expected_digest = connection.encrypted_credentials if connection else None
        actual_digest = connector_token_digest(connector_token)
        if (
            connection is None
            or connection.provider != ONE_C_PROVIDER
            or not expected_digest
            or not secrets.compare_digest(expected_digest, actual_digest)
        ):
            raise AppError("INVALID_CONNECTOR_TOKEN", "Invalid connector token", 401)
        return parts, connection

    async def authenticate_one_c_connector(self, connector_token: str):
        """Authenticate the clinic extension using the existing connector token."""

        return await self._connector_connection(connector_token)

    async def one_c_connector_branch_code_map(
        self, tenant_id: UUID, connection_id: UUID
    ) -> dict[str, str]:
        return await self.repository.one_c_branch_code_map(tenant_id, connection_id)

    async def ingest_one_c_operational_batch(
        self,
        *,
        tenant_id: UUID,
        connection_id: UUID,
        branch_code_map: dict[str, str],
        payload: OneCOperationalBatchRequest,
    ) -> OneCOperationalBatchResponse:
        """Upsert a bounded, normalized batch from the local 1C extension.

        Stable 1C GUIDs are canonical external ids, so retrying a batch is
        naturally idempotent.  Expected row-level validation errors are
        returned to the connector; unexpected database failures still abort
        the request and transaction instead of pretending that data arrived.
        """

        upserted = 0
        errors: list[OneCOperationalRecordError] = []
        normalized_map = {key.casefold(): value for key, value in branch_code_map.items()}

        for index, record in enumerate(payload.records):
            data = dict(record.data)
            external_id = str(data.get("external_id") or "").strip() or None
            branch_key = str(data.pop("branch_key", "") or "").strip().casefold()
            branch_label = str(data.pop("branch_label", "") or "").strip()
            if branch_key:
                branch_code = normalized_map.get(branch_key)
                if branch_code is None and branch_label:
                    branch_code = await self.repository.match_one_c_branch_code(
                        tenant_id, branch_label
                    )
                if branch_code is None:
                    branch_code = await self.repository.single_active_branch_code(tenant_id)
                if branch_code is not None:
                    data["branch_code"] = branch_code

            try:
                await self.canonical_writer.write(
                    tenant_id=tenant_id,
                    target_entity=record.target_entity,
                    data=data,
                )
            except CanonicalWriteError as exc:
                errors.append(OneCOperationalRecordError(
                    index=index,
                    target_entity=record.target_entity,
                    external_id=external_id,
                    message=str(exc)[:1000],
                ))
                continue
            upserted += 1

        await self.repository.mark_connection_synced(
            await self.repository.get_connection(tenant_id, connection_id),
            entity="operational_batch",
            synced_at=datetime.now(UTC),
            received=len(payload.records),
            upserted=upserted,
            rejected=len(errors),
        )
        return OneCOperationalBatchResponse(
            batch_id=payload.batch_id,
            received=len(payload.records),
            upserted=upserted,
            rejected=len(errors),
            cursor=payload.cursor,
            errors=errors,
        )

    async def mark_one_c_report_received(self, tenant_id: UUID, connection_id: UUID, count: int) -> None:
        connection = await self.repository.get_connection(tenant_id, connection_id)
        await self.repository.mark_connection_synced(
            connection, entity="report_snapshot", synced_at=datetime.now(UTC),
            received=count, upserted=count,
        )

    async def create_mapping_profile(
        self, user: User, connection_id: UUID, definition: MappingDefinition
    ) -> MappingProfileResponse:
        self._require_owner(user)
        await self._connection(user.tenant_id, connection_id)
        if definition.target_entity not in self.canonical_writer.SUPPORTED_TARGETS:
            raise AppError(
                "UNSUPPORTED_CANONICAL_TARGET",
                f"Unsupported canonical target '{definition.target_entity}'",
                422,
            )
        profile = await self.repository.create_mapping_profile(
            tenant_id=user.tenant_id,
            connection_id=connection_id,
            definition=definition,
        )
        return MappingProfileResponse.model_validate(profile)

    async def list_mapping_profiles(
        self, user: User, connection_id: UUID
    ) -> MappingProfileListResponse:
        self._require_owner(user)
        await self._connection(user.tenant_id, connection_id)
        profiles = await self.repository.list_mapping_profiles(user.tenant_id, connection_id)
        items = [MappingProfileResponse.model_validate(item) for item in profiles]
        return MappingProfileListResponse(items=items, total=len(items))

    async def delete_mapping_profile(
        self, user: User, connection_id: UUID, mapping_profile_id: UUID
    ) -> None:
        self._require_owner(user)
        await self._connection(user.tenant_id, connection_id)
        deleted = await self.repository.deactivate_mapping_profile(
            tenant_id=user.tenant_id,
            connection_id=connection_id,
            mapping_profile_id=mapping_profile_id,
        )
        if not deleted:
            raise AppError("MAPPING_PROFILE_NOT_FOUND", "Mapping profile not found", 404)

    async def ingest(
        self,
        user: User,
        *,
        connection_id: UUID,
        mapping_profile_id: UUID,
        adapter: IntegrationAdapter,
    ) -> IngestionSummaryResponse:
        self._require_owner(user)
        await self._connection(user.tenant_id, connection_id)
        profile = await self.repository.get_mapping_profile(
            tenant_id=user.tenant_id,
            connection_id=connection_id,
            mapping_profile_id=mapping_profile_id,
        )
        if profile is None:
            raise AppError("MAPPING_PROFILE_NOT_FOUND", "Mapping profile not found", 404)
        definition = MappingDefinition.model_validate(profile.rules)
        mapper = CanonicalMapper(definition)
        run = await self.repository.create_sync_run(user.tenant_id, connection_id)
        records_read = 0
        normalized = 0
        quarantined = 0
        duplicates = 0

        try:
            async for source_record in adapter.fetch():
                records_read += 1
                raw_record, created = await self.repository.store_raw_record(
                    tenant_id=user.tenant_id,
                    connection_id=connection_id,
                    sync_run_id=run.id,
                    source_entity=source_record.source_entity,
                    source_record_id=source_record.external_id,
                    source_schema_version=source_record.schema_version,
                    record_hash=compute_record_hash(
                        source_record.source_entity, dict(source_record.payload)
                    ),
                    payload=dict(source_record.payload),
                )
                if not created:
                    duplicates += 1
                    continue

                result = mapper.normalize(source_record)
                if result.issues:
                    await self.repository.quarantine(
                        tenant_id=user.tenant_id,
                        raw_record=raw_record,
                        mapping_profile_id=profile.id,
                        issues=result.issues,
                    )
                    quarantined += 1
                    continue

                try:
                    target_record_id = await self.canonical_writer.write(
                        tenant_id=user.tenant_id,
                        target_entity=result.target_entity,
                        data=result.data,
                    )
                except CanonicalWriteError as exc:
                    await self.repository.quarantine(
                        tenant_id=user.tenant_id,
                        raw_record=raw_record,
                        mapping_profile_id=profile.id,
                        issues=[
                            MappingIssue(
                                code="CANONICAL_WRITE_FAILED",
                                message=str(exc),
                            )
                        ],
                    )
                    quarantined += 1
                    continue

                await self.repository.mark_normalized(
                    tenant_id=user.tenant_id,
                    raw_record=raw_record,
                    mapping_profile_id=profile.id,
                    target_entity=result.target_entity,
                    target_record_id=target_record_id,
                )
                normalized += 1
        except (InvalidTabularFile, UnsupportedTabularFile) as exc:
            await self.repository.finish_sync_run(
                run,
                status="failed",
                records_read=records_read,
                records_written=normalized,
                error_message=str(exc),
            )
            return IngestionSummaryResponse(
                sync_run_id=run.id,
                status="failed",
                records_read=records_read,
                records_normalized=normalized,
                records_quarantined=quarantined,
                records_duplicate=duplicates,
                error_message=str(exc),
            )

        await self.repository.finish_sync_run(
            run,
            status="completed_with_errors" if quarantined else "completed",
            records_read=records_read,
            records_written=normalized,
        )
        return IngestionSummaryResponse(
            sync_run_id=run.id,
            status="completed_with_errors" if quarantined else "completed",
            records_read=records_read,
            records_normalized=normalized,
            records_quarantined=quarantined,
            records_duplicate=duplicates,
        )

    async def _connection(self, tenant_id: UUID, connection_id: UUID):
        connection = await self.repository.get_connection(tenant_id, connection_id)
        if connection is None:
            raise AppError("INTEGRATION_NOT_FOUND", "Integration connection not found", 404)
        return connection

    @staticmethod
    def _require_owner(user: User) -> None:
        if user.role != UserRole.OWNER:
            raise AppError("FORBIDDEN", "Only the owner can manage integrations", 403)
