"""Private account settings and credential binding. This module makes no outbound requests."""

from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.credential_crypto import CredentialKeyring, decrypt_secret, encrypt_secret
from app.core.provider_target import TargetValidationError, _hostname
from app.services.course_step_store import document_bytes, one, query

TARGET_FIELDS = ("provider_type", "protocol", "base_url")


def normalize_base_url(value: str) -> str:
    # This is only canonicalization. Actual network access still requires the target guard.
    if value != value.strip() or any(
        ord(char) <= 32 or ord(char) == 127 or char in "\\?#" for char in value
    ):
        raise TargetValidationError
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or "@" in parsed.netloc:
            raise ValueError
        host = _hostname(parsed.hostname)
        port = parsed.port
        if port == 0:
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if port is not None and port != (443 if parsed.scheme == "https" else 80):
            authority += f":{port}"
        return urlunsplit((parsed.scheme, authority, parsed.path.rstrip("/"), "", ""))
    except ValueError:
        raise TargetValidationError from None


def account_aad(owner: UUID, connection: UUID, data: dict, generation: int) -> bytes:
    return document_bytes(["account-key-v1", str(owner), str(connection), generation,
                           *(data[key] for key in TARGET_FIELDS)])


def seal(owner: UUID, connection: UUID, data: dict, generation: int, secret: dict) -> bytes:
    return encrypt_secret(secret, account_aad(owner, connection, data, generation),
                          CredentialKeyring.from_environment())


def unseal(owner: UUID, row) -> dict[str, str]:
    from app.core.credential_crypto import CredentialFailure

    if row["owner_id"] != owner or row["kind"] != "provider" or row["envelope"] is None:
        raise CredentialFailure()
    return decrypt_secret(row["envelope"],
                          account_aad(owner, row["id"], row["data"], row["credential_version"]),
                          CredentialKeyring.from_environment())


async def lock_account(db: AsyncSession, owner: UUID) -> bool:
    row = await one(db, "SELECT id FROM users WHERE id=:owner AND kind='account' FOR UPDATE", owner=owner)
    return row is not None


async def get(db: AsyncSession, owner: UUID, kind: str, ident: UUID):
    return await one(db, """
        SELECT * FROM account_model_settings WHERE owner_id=:owner AND kind=:kind AND id=:ident
    """, owner=owner, kind=kind, ident=ident)


async def items(db: AsyncSession, owner: UUID, kind: str):
    return (await query(db, """
        SELECT * FROM account_model_settings WHERE owner_id=:owner AND kind=:kind ORDER BY id
    """, owner=owner, kind=kind)).mappings().all()


async def save(db: AsyncSession, owner: UUID, kind: str, ident: UUID, version: int, data: dict,
               *, credential_version: int = 0, envelope: bytes | None = None):
    return await one(db, """
        INSERT INTO account_model_settings(owner_id,kind,id,version,data,credential_version,envelope)
        VALUES (:owner,:kind,:ident,:version,CAST(:data AS jsonb),:credential_version,:envelope)
        ON CONFLICT (owner_id,kind,id) DO UPDATE SET version=EXCLUDED.version, data=EXCLUDED.data,
            credential_version=EXCLUDED.credential_version, envelope=EXCLUDED.envelope
        RETURNING *
    """, owner=owner, kind=kind, ident=ident, version=version, data=document_bytes(data).decode(),
        credential_version=credential_version, envelope=envelope)


async def remove(db: AsyncSession, owner: UUID, kind: str, ident: UUID) -> None:
    await query(db, "DELETE FROM account_model_settings WHERE owner_id=:owner AND kind=:kind AND id=:ident",
                owner=owner, kind=kind, ident=ident)
