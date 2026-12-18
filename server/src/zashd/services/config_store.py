"""Persistent configuration store: validation, password redaction, optimistic concurrency."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from ..config import AppConfig, SUPPORTED_SCHEMA_VERSION
from ..errors import ApiError
from ..models import ConfigRow, utcnow

_SETTINGS_KEY_RE = re.compile(r"^config/[A-Za-z0-9][A-Za-z0-9._/-]*$")
_IF_MATCH_RE = re.compile(r'^"([0-9]+)"$')
_ALLOWED_TOP_LEVEL = {"schemaVersion", "settings", "backends", "activeUuid"}
_BACKEND_REQUIRED = {"uuid", "type", "protocol", "host", "port"}
_BACKEND_ALLOWED = {
    "uuid",
    "type",
    "protocol",
    "host",
    "port",
    "secondaryPath",
    "password",
    "username",
    "label",
    "disableUpgradeCore",
    "disableTunMode",
    "hasPassword",  # read-only output; tolerated and ignored on input
}
_BACKEND_OPTIONAL_STR = ("username", "label")
_BACKEND_OPTIONAL_BOOL = ("disableUpgradeCore", "disableTunMode")
_IMAGE_KEYS = ("config/custom-background-image", "config/icon-reflect-list")


@dataclass
class Actor:
    sub: str | None = None
    name: str | None = None


@dataclass
class ConfigSnapshot:
    schema_version: int
    revision: int
    settings: dict[str, str] = field(default_factory=dict)
    backends: list[dict[str, Any]] = field(default_factory=list)
    active_uuid: str = ""
    updated_at: datetime | None = None
    updated_by_sub: str | None = None
    updated_by_name: str | None = None


def etag_for(revision: int) -> str:
    return f'"{revision}"'


def parse_if_match_header(value: str | None) -> int | None:
    if value is None:
        return None
    raw = value.strip()
    match = _IF_MATCH_RE.match(raw)
    if not match:
        raise ApiError(400, "invalid_if_match", "If-Match must be a quoted revision, e.g. If-Match: \"3\"")
    return int(match.group(1))


def _snapshot_from_row(row: ConfigRow) -> ConfigSnapshot:
    return ConfigSnapshot(
        schema_version=row.schema_version,
        revision=row.revision,
        settings=copy.deepcopy(row.settings or {}),
        backends=copy.deepcopy(row.backends or []),
        active_uuid=row.active_uuid or "",
        updated_at=row.updated_at,
        updated_by_sub=row.updated_by_sub,
        updated_by_name=row.updated_by_name,
    )


def redact_backends(backends: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for backend in backends:
        redacted = {k: copy.deepcopy(v) for k, v in backend.items() if k != "password"}
        redacted["hasPassword"] = bool(backend.get("password"))
        out.append(redacted)
    return out


def _validate_image_url(value: Any, label: str) -> None:
    if not isinstance(value, str):
        raise ApiError(422, "validation_error", f"{label} must be an http(s) URL string")
    raw = value.strip()
    if not raw:
        return
    lowered = raw.lower()
    if lowered.startswith("data:") or lowered.startswith("local-image-") or lowered.startswith("blob:"):
        raise ApiError(422, "validation_error", f"{label} must be an http(s) URL; data/local image values are not supported")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw) or "\\" in raw:
        raise ApiError(422, "validation_error", f"{label} must be an http(s) URL")
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ApiError(422, "validation_error", f"{label} must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ApiError(422, "validation_error", f"{label} must not contain credentials")
    if len(raw) > 8192:
        raise ApiError(422, "validation_error", f"{label} is too long")


def validate_settings(settings: Any, limits: Any) -> dict[str, str]:
    if not isinstance(settings, dict):
        raise ApiError(422, "validation_error", "settings must be an object")
    if len(settings) > limits.max_settings_keys:
        raise ApiError(422, "validation_error", f"settings has too many keys (max {limits.max_settings_keys})")
    out: dict[str, str] = {}
    for key, value in settings.items():
        if not isinstance(key, str):
            raise ApiError(422, "validation_error", "settings keys must be strings")
        if len(key) > limits.max_key_length:
            raise ApiError(422, "validation_error", f"settings key is too long: {key[:40]}...")
        if not _SETTINGS_KEY_RE.match(key):
            raise ApiError(422, "validation_error", f"invalid settings key {key!r}; only config/* keys are allowed")
        if not isinstance(value, str):
            raise ApiError(422, "validation_error", f"{key}: settings values must be strings")
        if len(value.encode("utf-8")) > limits.max_value_bytes:
            raise ApiError(422, "validation_error", f"{key}: value exceeds max-value-bytes")
        if key == "config/custom-background-image":
            _validate_image_url(value, key)
        elif key == "config/icon-reflect-list":
            _validate_icon_reflect_list(value)
        out[key] = value
    try:
        serialized = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ApiError(422, "validation_error", "settings is not JSON-serializable") from exc
    if len(serialized) > limits.max_total_bytes:
        raise ApiError(413, "payload_too_large", f"settings exceeds max-total-bytes ({limits.max_total_bytes} bytes)")
    return out


def _validate_icon_reflect_list(value: str) -> None:
    if not value.strip():
        raise ApiError(422, "validation_error", "config/icon-reflect-list must be a JSON array")
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(422, "validation_error", "config/icon-reflect-list must be valid JSON") from exc
    if not isinstance(parsed, list):
        raise ApiError(422, "validation_error", "config/icon-reflect-list must be a JSON array")
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise ApiError(422, "validation_error", f"config/icon-reflect-list[{index}] must be an object")
        icon = item.get("icon")
        if not isinstance(icon, str) or not icon.strip():
            raise ApiError(422, "validation_error", f"config/icon-reflect-list[{index}].icon must be an http(s) URL")
        _validate_image_url(icon, f"config/icon-reflect-list[{index}].icon")
        for field_name in ("name", "uuid"):
            if field_name in item and not isinstance(item[field_name], str):
                raise ApiError(422, "validation_error", f"config/icon-reflect-list[{index}].{field_name} must be a string")


def _validate_backend_host(host: Any, limits: Any) -> str:
    if not isinstance(host, str):
        raise ApiError(422, "validation_error", "backends[].host must be a string")
    raw = host.strip()
    if not raw or len(raw) > 253:
        raise ApiError(422, "validation_error", "backends[].host has an invalid length")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ApiError(422, "validation_error", "backends[].host contains control characters")
    if any(ch in raw for ch in "/\\?#@ ") and not raw.startswith("["):
        raise ApiError(422, "validation_error", "backends[].host must be a hostname or IP address")
    if raw.startswith("[") and not raw.endswith("]"):
        raise ApiError(422, "validation_error", "backends[].host has invalid brackets")
    return raw


def _validate_backend_port(port: Any) -> str:
    if not isinstance(port, str) or not port.isdigit():
        raise ApiError(422, "validation_error", "backends[].port must be a numeric string")
    number = int(port)
    if not (1 <= number <= 65535):
        raise ApiError(422, "validation_error", "backends[].port is out of range")
    return port


def _validate_backend_secondary_path(path: Any, limits: Any) -> str:
    if path is None:
        return ""
    if not isinstance(path, str):
        raise ApiError(422, "validation_error", "backends[].secondaryPath must be a string")
    if len(path) > limits.max_backend_string_length:
        raise ApiError(422, "validation_error", "backends[].secondaryPath is too long")
    if path == "":
        return ""
    if not path.startswith("/") or "?" in path or "#" in path or "\\" in path:
        raise ApiError(422, "validation_error", "backends[].secondaryPath must be an absolute path without query/fragment")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        raise ApiError(422, "validation_error", "backends[].secondaryPath contains control characters")
    return path


def validate_backends(backends: Any, limits: Any) -> list[dict[str, Any]]:
    if not isinstance(backends, list):
        raise ApiError(422, "validation_error", "backends must be an array")
    if len(backends) > limits.max_backends:
        raise ApiError(422, "validation_error", f"too many backends (max {limits.max_backends})")
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for index, item in enumerate(backends):
        if not isinstance(item, dict):
            raise ApiError(422, "validation_error", f"backends[{index}] must be an object")
        unknown = set(item) - _BACKEND_ALLOWED
        if unknown:
            raise ApiError(
                422,
                "validation_error",
                f"backends[{index}] has unknown field(s): {', '.join(sorted(unknown))}",
            )
        missing = _BACKEND_REQUIRED - set(item)
        if missing:
            raise ApiError(
                422,
                "validation_error",
                f"backends[{index}] is missing required field(s): {', '.join(sorted(missing))}",
            )
        uuid = item.get("uuid")
        if not isinstance(uuid, str) or not uuid.strip():
            raise ApiError(422, "validation_error", f"backends[{index}].uuid must be a non-empty string")
        uuid = uuid.strip()
        if len(uuid) > 128 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in uuid):
            raise ApiError(422, "validation_error", f"backends[{index}].uuid is invalid")
        if uuid in seen:
            raise ApiError(422, "validation_error", f"backends[{index}].uuid is duplicated")
        seen.add(uuid)
        btype = item.get("type")
        if btype not in ("clash", "dae"):
            raise ApiError(422, "validation_error", f"backends[{index}].type must be clash or dae")
        protocol = item.get("protocol")
        if protocol not in ("http", "https"):
            raise ApiError(422, "validation_error", f"backends[{index}].protocol must be http or https")
        host = _validate_backend_host(item.get("host"), limits)
        port = _validate_backend_port(item.get("port"))
        secondary_path = _validate_backend_secondary_path(item.get("secondaryPath", ""), limits)
        password = item.get("password")
        if password is not None and not isinstance(password, str):
            raise ApiError(422, "validation_error", f"backends[{index}].password must be a string or null")
        if isinstance(password, str) and len(password) > limits.max_backend_string_length:
            raise ApiError(422, "validation_error", f"backends[{index}].password is too long")
        out: dict[str, Any] = {
            "uuid": uuid,
            "type": btype,
            "protocol": protocol,
            "host": host,
            "port": port,
            "secondaryPath": secondary_path,
            "password": password,
        }
        for field_name in _BACKEND_OPTIONAL_STR:
            if field_name in item and item[field_name] is not None:
                val = item[field_name]
                if not isinstance(val, str):
                    raise ApiError(422, "validation_error", f"backends[{index}].{field_name} must be a string")
                if len(val) > limits.max_backend_string_length:
                    raise ApiError(422, "validation_error", f"backends[{index}].{field_name} is too long")
                if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val):
                    raise ApiError(422, "validation_error", f"backends[{index}].{field_name} contains control characters")
                out[field_name] = val
        for field_name in _BACKEND_OPTIONAL_BOOL:
            if field_name in item and item[field_name] is not None:
                val = item[field_name]
                if not isinstance(val, bool):
                    raise ApiError(422, "validation_error", f"backends[{index}].{field_name} must be a boolean")
                out[field_name] = val
        cleaned.append(out)
    return cleaned


def _validate_payload_schema(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ApiError(422, "validation_error", "request body must be a JSON object")
    unknown = set(payload) - _ALLOWED_TOP_LEVEL
    if unknown:
        raise ApiError(422, "validation_error", f"unknown field(s): {', '.join(sorted(unknown))}")
    if "schemaVersion" not in payload:
        raise ApiError(422, "validation_error", "schemaVersion is required")
    version = payload["schemaVersion"]
    if isinstance(version, bool) or not isinstance(version, int) or version != SUPPORTED_SCHEMA_VERSION:
        raise ApiError(422, "unsupported_schema", f"schemaVersion must be {SUPPORTED_SCHEMA_VERSION}")
    return payload


def apply_password_preservation(
    new_backends: list[dict[str, Any]], old_backends: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    old_by_uuid = {b.get("uuid"): b.get("password") for b in old_backends if isinstance(b, dict)}
    result: list[dict[str, Any]] = []
    for item in new_backends:
        backend = copy.deepcopy(item)
        supplied = backend.get("password", None)
        if supplied is not None:
            password = supplied
        else:
            existing = old_by_uuid.get(backend.get("uuid"))
            password = existing if isinstance(existing, str) else ""
        backend["password"] = password
        result.append(backend)
    return result


class ConfigStore:
    def __init__(self, config: AppConfig, session_factory: async_sessionmaker[AsyncSession], engine: AsyncEngine) -> None:
        self.config = config
        self.session_factory = session_factory
        self.engine = engine

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    async def _ensure_row(self, session: AsyncSession) -> None:
        if self.dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            stmt = pg_insert(ConfigRow).values(id=1).on_conflict_do_nothing(index_elements=["id"])
            await session.execute(stmt)
        elif self.dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            stmt = sqlite_insert(ConfigRow).values(id=1).on_conflict_do_nothing(index_elements=["id"])
            await session.execute(stmt)
        else:  # pragma: no cover
            existing = await session.get(ConfigRow, 1)
            if existing is None:
                session.add(ConfigRow(id=1))
                await session.flush()

    async def get_snapshot(self) -> ConfigSnapshot:
        async with self.session_factory() as session:
            async with session.begin():
                await self._ensure_row(session)
                row = await session.get(ConfigRow, 1)
                if row is None:  # pragma: no cover - defensive
                    raise ApiError(500, "internal_error", "configuration row missing")
                return _snapshot_from_row(row)

    async def update(
        self,
        payload: Any,
        *,
        expected_revision: int | None,
        full_replace: bool,
        actor: Actor,
    ) -> ConfigSnapshot:
        body = _validate_payload_schema(payload)
        if full_replace and not {"settings", "backends", "activeUuid"}.issubset(body):
            raise ApiError(
                400,
                "if_match_required",
                "If-Match is required unless performing a full configuration sync (settings, backends and activeUuid)",
            )
        if not full_replace and "If-Match" not in body:  # pragma: no cover - defensive; header handled by route
            pass
        if not full_replace:
            # For If-Match requests, conflict detection is done against the current row
            # before validation so that clients get a prompt 409 on stale revisions.
            pass
        attempts = 1 if expected_revision is not None else 5
        last_revision: int | None = None
        for attempt in range(attempts):
            async with self.session_factory() as session:
                async with session.begin():
                    await self._ensure_row(session)
                    stmt_sel = select(ConfigRow).where(ConfigRow.id == 1)
                    if self.dialect == "postgresql":
                        stmt_sel = stmt_sel.with_for_update()
                    row = (await session.execute(stmt_sel)).scalar_one_or_none()
                    if row is None:  # pragma: no cover
                        raise ApiError(500, "internal_error", "configuration row missing")
                    last_revision = row.revision
                    if expected_revision is not None and row.revision != expected_revision:
                        raise ApiError(
                            409,
                            "revision_conflict",
                            f"configuration revision conflict (current revision {row.revision})",
                            headers={"ETag": etag_for(row.revision)},
                        )
                    has_any_field = any(key in body for key in ("settings", "backends", "activeUuid"))
                    if not has_any_field:
                        raise ApiError(422, "validation_error", "at least one of settings, backends or activeUuid must be provided")

                    old_settings = copy.deepcopy(row.settings or {})
                    old_backends = copy.deepcopy(row.backends or [])
                    old_active = row.active_uuid or ""

                    if "settings" in body:
                        final_settings = validate_settings(body["settings"], self.config.config)
                    else:
                        final_settings = old_settings

                    if "backends" in body:
                        validated = validate_backends(body["backends"], self.config.config)
                        final_backends = apply_password_preservation(validated, old_backends)
                    else:
                        final_backends = old_backends

                    uuids = [b["uuid"] for b in final_backends]
                    if final_backends:
                        if "activeUuid" in body:
                            active = body["activeUuid"]
                            if not isinstance(active, str):
                                raise ApiError(422, "validation_error", "activeUuid must be a string")
                            if active not in uuids:
                                raise ApiError(422, "validation_error", "activeUuid must reference an existing backend")
                            final_active = active
                        else:
                            if old_active in uuids:
                                final_active = old_active
                            else:
                                raise ApiError(
                                    422,
                                    "validation_error",
                                    "activeUuid must be provided when the active backend is removed or changed",
                                )
                    else:
                        if "activeUuid" in body:
                            active = body["activeUuid"]
                            if not isinstance(active, str):
                                raise ApiError(422, "validation_error", "activeUuid must be a string")
                            if active != "":
                                raise ApiError(422, "validation_error", "activeUuid must be empty when there are no backends")
                        final_active = ""

                    now = utcnow()
                    new_revision = row.revision + 1
                    update_stmt = (
                        update(ConfigRow)
                        .where(ConfigRow.id == 1, ConfigRow.revision == row.revision)
                        .values(
                            schema_version=SUPPORTED_SCHEMA_VERSION,
                            revision=new_revision,
                            settings=final_settings,
                            backends=final_backends,
                            active_uuid=final_active,
                            updated_at=now,
                            updated_by_sub=actor.sub,
                            updated_by_name=actor.name,
                        )
                        .returning(ConfigRow.revision)
                    )
                    result = await session.execute(update_stmt)
                    updated_revision = result.scalar_one_or_none()
                    if updated_revision is None:
                        # Lost a race between the read and the guarded update.
                        if expected_revision is not None:
                            current = (
                                await session.execute(select(ConfigRow.revision).where(ConfigRow.id == 1))
                            ).scalar_one_or_none()
                            current = current if current is not None else row.revision
                            raise ApiError(
                                409,
                                "revision_conflict",
                                f"configuration revision conflict (current revision {current})",
                                headers={"ETag": etag_for(current)},
                            )
                        continue  # retry browser full replace
                    return ConfigSnapshot(
                        schema_version=SUPPORTED_SCHEMA_VERSION,
                        revision=updated_revision,
                        settings=copy.deepcopy(final_settings),
                        backends=copy.deepcopy(final_backends),
                        active_uuid=final_active,
                        updated_at=now,
                        updated_by_sub=actor.sub,
                        updated_by_name=actor.name,
                    )
            # end transaction
        raise ApiError(
            409,
            "revision_conflict",
            f"configuration revision conflict (current revision {last_revision})",
            headers={"ETag": etag_for(last_revision if last_revision is not None else 0)},
        )


def config_envelope(snapshot: ConfigSnapshot) -> dict[str, Any]:
    from ..db import isoformat_utc

    return {
        "schemaVersion": snapshot.schema_version,
        "revision": snapshot.revision,
        "configured": bool(snapshot.backends),
        "settings": snapshot.settings,
        "backends": redact_backends(snapshot.backends),
        "activeUuid": snapshot.active_uuid,
        "updatedAt": isoformat_utc(snapshot.updated_at),
        "updatedBy": {"sub": snapshot.updated_by_sub, "name": snapshot.updated_by_name},
    }
