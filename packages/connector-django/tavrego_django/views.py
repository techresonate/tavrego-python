import logging
from contextlib import contextmanager

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse
from django.views.decorators.csrf import csrf_exempt

from tavrego_connector.protocol import METHODS, Protocol, authorized, encode
from . import changes
from .core import ConnectorError, tavrego
from .models import Receipt as ReceiptRow

log = logging.getLogger("tavrego_django")


class DjangoReceipts:
    def __init__(self):
        self.using = getattr(settings, "TAVREGO_DATABASE", "default")
        self.rows = ReceiptRow.objects.using(self.using)

    @contextmanager
    def transaction(self):
        with transaction.atomic(using=self.using):
            yield self

    def savepoint(self):
        return transaction.atomic(using=self.using)

    def reserve(self, operation_id, binding):
        try:
            with self.savepoint():
                self.rows.create(operation_id=operation_id, binding=binding, result=None)
            return True
        except IntegrityError:
            return False

    def find(self, operation_id):
        return self.rows.filter(operation_id=operation_id).first()

    def save(self, operation_id, result):
        self.rows.filter(operation_id=operation_id).update(result=result)

    def notify_after_commit(self, tenant_id):
        changes.notify_record_changed(tenant_id, using=self.using)


def _reply(status, encoded):
    response = HttpResponse(encoded, status=status, content_type="application/json")
    response["Cache-Control"] = "no-store"
    return response


def _error(status: int, message=None) -> HttpResponse:
    error = ConnectorError(status)
    return _reply(error.status, encode({"error": message or error.message}))


@csrf_exempt
def connector(request, endpoint):
    key = getattr(settings, "TAVREGO_CONNECTOR_KEY", "")
    supplied = request.headers.get("X-Connector-Key", "")
    if not authorized(key, supplied):
        return _error(401, "Unauthorized.")
    if (endpoint not in METHODS
            or endpoint == "knowledge-access" and tavrego.knowledge_resolver is None
            or endpoint == "page-observation" and tavrego.page_observation_resolver is None):
        return _error(404, "This route is unavailable.")
    try:
        protocol = Protocol(tavrego, getattr(settings, "TAVREGO_APP_ID", None),
                            getattr(settings, "TAVREGO_ENVIRONMENT", "production"), DjangoReceipts(), changes)
        return _reply(200, protocol.dispatch(endpoint, request.method, request.headers.get("Authorization", ""), lambda: request.body))
    except ConnectorError as error:
        return _error(error.status, error.message)
    except (Http404, ObjectDoesNotExist):
        return _error(404)
    except PermissionDenied:
        return _error(403)
    except ValidationError:
        return _error(400)
    except Exception as error:  # callback failures never reach Tavrego in detail
        log.error("Tavrego connector request failed (%s).", type(error).__name__)
        return _error(503)
