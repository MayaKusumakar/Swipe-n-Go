"""Push notification settings for the signed-in account: which phones get pushes, and which
categories they want to hear about (see services/push_service.py)."""
import re

from flask import Blueprint, current_app, g, jsonify, request

from api.errors import error_response
from api.event_input import CATEGORY_PATTERN
from models import Device

notifications_bp = Blueprint("notifications", __name__, url_prefix="/api/me")

# APNs device tokens are hex (64 characters today; Apple says not to assume a fixed length).
_TOKEN = re.compile(r"^[0-9a-f]{32,200}$")
ENVIRONMENTS = ("sandbox", "production")
MAX_INTERESTS = 20


def _now():
    return current_app.extensions["event_service"].now()


@notifications_bp.put("/devices/<token>")
def register_device(token):
    """Body: {"environment": "production" | "sandbox"}. Moves the phone to this account if it was
    signed in to another one."""
    token = token.lower()
    if not _TOKEN.fullmatch(token):
        return error_response(400, "invalid_device", "token must be an APNs device token (hex)")
    body = request.get_json(silent=True)
    environment = body.get("environment", "production") if isinstance(body, dict) else "production"
    if environment not in ENVIRONMENTS:
        return error_response(400, "invalid_device", "environment must be \"production\" or \"sandbox\"")
    device = Device(token=token, user_id=g.user.id, environment=environment, updated_at=_now())
    current_app.extensions["device_repository"].register(device)
    return jsonify({"token": token, "environment": environment,
                    "push_enabled": current_app.extensions["notification_service"].enabled})


@notifications_bp.delete("/devices/<token>")
def unregister_device(token):
    """Signing out, or notifications turned off in the app: this phone stops getting pushes."""
    removed = current_app.extensions["device_repository"].unregister(token.lower(), g.user.id)
    return jsonify({"removed": removed})


@notifications_bp.put("/interests")
def set_interests():
    """Body: {"interests": ["sports", "tech"]}. New events in these categories send a push."""
    body = request.get_json(silent=True)
    interests = body.get("interests") if isinstance(body, dict) else None
    if (not isinstance(interests, list) or len(interests) > MAX_INTERESTS
            or not all(isinstance(i, str) and CATEGORY_PATTERN.match(i) for i in interests)):
        return error_response(400, "invalid_interests",
                              f"interests must be a list of up to {MAX_INTERESTS} lowercase category names")
    users = current_app.extensions["user_repository"]
    user = users.set_interests(g.user.id, list(dict.fromkeys(interests)), _now(), email=g.user.email, name=g.user.name)
    return jsonify({"interests": user.interests})
