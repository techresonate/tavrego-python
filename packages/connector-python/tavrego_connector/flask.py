"""Mount a connector in a Flask application."""
from flask import Blueprint, Response, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from .jsondata import MAX_BYTES
from .postgres import Connector, error


def blueprint(connector: Connector) -> Blueprint:
    routes = Blueprint("tavrego", __name__)

    @routes.route("/connector/<endpoint>", provide_automatic_options=False,
                  methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
    def dispatch(endpoint):
        def reply(result):
            status, body = result
            return Response(body, status, {"Cache-Control": "no-store"}, mimetype="application/json")

        key = request.headers.get("X-Connector-Key", "")
        rejection = connector.reject(key, endpoint, request.method)
        if rejection:
            return reply(rejection)
        body = b""
        if request.method == "POST":
            try:
                body = request.stream.read(MAX_BYTES + 1)
            except RequestEntityTooLarge:
                return reply(error(413))
            except BadRequest:
                return reply(error(400))
        return reply(connector.handle(key, endpoint, request.method, request.headers.get("Authorization", ""), body))

    return routes
