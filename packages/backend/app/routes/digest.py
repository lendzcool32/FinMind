import logging

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from ..services.digest import weekly_digest

bp = Blueprint("digest", __name__)
logger = logging.getLogger("finmind.digest")


@bp.get("/weekly")
@jwt_required()
def weekly():
    uid = int(get_jwt_identity())
    try:
        payload = weekly_digest(
            uid,
            week_start=request.args.get("week_start") or request.args.get("week"),
            currency=request.args.get("currency"),
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    logger.info("Weekly digest served user=%s week=%s", uid, payload["week"])
    return jsonify(payload)
