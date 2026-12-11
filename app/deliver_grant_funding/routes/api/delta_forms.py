import hashlib
import hmac
import time
from uuid import UUID

from flask import abort, current_app, jsonify, redirect, request, session, url_for
from flask.typing import ResponseReturnValue
from flask_login import login_user
from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from app.common.data.interfaces.collections import create_collection
from app.common.data.interfaces.exceptions import DuplicateValueError
from app.common.data.interfaces.grants import create_grant, grant_code_exists
from app.common.data.interfaces.user import upsert_user_by_email
from app.common.data.models import Collection, Form, Grant, Group, Question
from app.common.data.models_user import User, UserRole
from app.common.data.types import AuthMethodEnum, CollectionType, RoleEnum
from app.config import Environment
from app.deliver_grant_funding.routes.api import deliver_grant_funding_api_blueprint
from app.extensions import db

DELTA_CONTAINER_GRANT_CODE = "DELTA"
DELTA_SESSION_TOKEN_MAX_AGE_SECONDS = 120


def _require_sidecar_mode() -> None:
    if not current_app.config.get("DELTA_SIDECAR_MODE", False):
        abort(404)


def _is_local_env() -> bool:
    return current_app.config.get("FLASK_ENV") in (Environment.LOCAL, Environment.UNIT_TEST)


def _require_sidecar_api_auth() -> None:
    secret = str(current_app.config.get("DELTA_SIDECAR_SHARED_SECRET") or "")
    if not secret:
        if _is_local_env():
            return
        abort(403)

    auth_header = request.headers.get("Authorization", "")
    prefix = "Bearer "
    if not auth_header.startswith(prefix):
        abort(401)

    token = auth_header[len(prefix) :]
    if not hmac.compare_digest(token, secret):
        abort(401)


def _verify_session_signature(raw_username: str, next_path: str) -> None:
    secret = str(current_app.config.get("DELTA_SIDECAR_SHARED_SECRET") or "")
    if not secret:
        if _is_local_env():
            return
        abort(403)

    ts_raw = request.args.get("ts")
    sig = request.args.get("sig")
    if not ts_raw or not sig:
        abort(403)

    try:
        ts = int(ts_raw)
    except ValueError:
        abort(403)

    if abs(int(time.time()) - ts) > DELTA_SESSION_TOKEN_MAX_AGE_SECONDS:
        abort(403)

    message = f"{raw_username}\n{next_path}\n{ts}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        abort(403)


def _get_or_create_delta_grant() -> Grant:
    grant = grant_code_exists(DELTA_CONTAINER_GRANT_CODE)
    if grant is not None:
        return grant

    grant = create_grant(
        ggis_number="DELTA-POC",
        name="Delta Forms",
        code=DELTA_CONTAINER_GRANT_CODE,
        description="Container grant for Delta FS Form Builder proof of concept",
        primary_contact_name="Delta",
        primary_contact_email="delta@communities.gov.uk",
    )
    db.session.commit()
    return grant


def _get_or_create_delta_user(raw_username: str | None) -> User:
    username = (raw_username or "delta-user").strip() or "delta-user"
    internal_domains = current_app.config.get("INTERNAL_DOMAINS") or ("@communities.gov.uk",)
    if "@" in username and username.lower().endswith(tuple(d.lower() for d in internal_domains)):
        email = username
    else:
        local_part = username.replace("@", ".").replace("!", ".")
        email = f"{local_part}{internal_domains[0]}"
    user = upsert_user_by_email(email_address=email, name=username)

    has_admin = any(
        RoleEnum.ADMIN in role.permissions and role.organisation_id is None and role.grant_id is None
        for role in user.roles
    )
    if not has_admin:
        db.session.add(
            UserRole(
                user_id=user.id,
                organisation_id=None,
                grant_id=None,
                permissions=[RoleEnum.MEMBER, RoleEnum.ADMIN],
            )
        )
        db.session.flush()

    db.session.commit()
    return user


def _serialize_collection(collection: Collection, *, include_details: bool = False) -> dict[str, object]:
    builder_path = url_for(
        "deliver_grant_funding.list_collection_sections",
        grant_id=collection.grant_id,
        collection_type=collection.type,
        collection_id=collection.id,
    )
    updated_at = collection.updated_at_utc or collection.created_at_utc
    payload: dict[str, object] = {
        "id": str(collection.id),
        "grantId": str(collection.grant_id),
        "name": collection.name,
        "slug": collection.slug,
        "status": str(collection.status.value).lower(),
        "updatedAt": updated_at.isoformat() if updated_at else None,
        "updatedBy": collection.created_by.email if collection.created_by else "delta-user",
        "builderPath": builder_path,
    }
    if include_details:
        sections = list(collection.forms)
        questions_count = 0
        groups_count = 0
        for form in sections:
            for component in form.cached_all_components:
                if isinstance(component, Question):
                    questions_count += 1
                elif isinstance(component, Group):
                    groups_count += 1
        payload["sectionsCount"] = len(sections)
        payload["groupsCount"] = groups_count
        payload["questionsCount"] = questions_count
    return payload


@deliver_grant_funding_api_blueprint.get("/delta/forms")
def list_delta_forms() -> ResponseReturnValue:
    _require_sidecar_mode()
    _require_sidecar_api_auth()
    grant = _get_or_create_delta_grant()
    freetext = (request.args.get("freetext") or "").strip().lower()

    stmt = (
        select(Collection)
        .where(Collection.grant_id == grant.id)
        .options(joinedload(Collection.created_by))
        .order_by(Collection.updated_at_utc.desc())
    )
    collections = db.session.scalars(stmt).all()
    if freetext:
        collections = [c for c in collections if freetext in c.name.lower() or freetext in c.slug.lower()]

    forms = [_serialize_collection(c) for c in collections]
    return jsonify({"forms": forms, "total": len(forms)}), 200


@deliver_grant_funding_api_blueprint.post("/delta/forms")
def create_delta_form() -> ResponseReturnValue:
    _require_sidecar_mode()
    _require_sidecar_api_auth()
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Form name is required"}), 400

    username = data.get("username") or request.headers.get("X-Delta-User")
    grant = _get_or_create_delta_grant()
    user = _get_or_create_delta_user(str(username) if username else None)

    try:
        collection = create_collection(
            name=name,
            user=user,
            grant=grant,
            type_=CollectionType.MONITORING_REPORT,
        )
        db.session.commit()
    except DuplicateValueError:
        return jsonify({"error": f"A Funding Service form named '{name}' already exists"}), 409

    return jsonify(_serialize_collection(collection, include_details=True)), 201


@deliver_grant_funding_api_blueprint.get("/delta/forms/<uuid:collection_id>")
def get_delta_form(collection_id: UUID) -> ResponseReturnValue:
    _require_sidecar_mode()
    _require_sidecar_api_auth()
    stmt = (
        select(Collection)
        .where(Collection.id == collection_id)
        .options(
            joinedload(Collection.created_by),
            selectinload(Collection.forms).selectinload(Form._all_components),
        )
    )
    collection = db.session.scalars(stmt).one_or_none()
    if collection is None:
        return jsonify({"error": "Form not found"}), 404

    return jsonify(_serialize_collection(collection, include_details=True)), 200


@deliver_grant_funding_api_blueprint.get("/delta/session")
def delta_sidecar_session() -> ResponseReturnValue:
    """Establish a Flask-Login session for the embedded Delta iframe and redirect to the FS builder."""
    _require_sidecar_mode()
    raw_username = (request.args.get("user") or request.headers.get("X-Delta-User") or "").strip()
    next_path = request.args.get("next") or "/deliver/grants"
    if not next_path.startswith("/deliver/") or next_path.startswith("//"):
        abort(400)

    _verify_session_signature(raw_username, next_path)

    user = _get_or_create_delta_user(raw_username or None)
    login_user(user)
    session["auth"] = AuthMethodEnum.SSO
    return redirect(next_path)
