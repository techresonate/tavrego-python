from django.db import models


class Receipt(models.Model):
    """One row per operation ID, saved in the same transaction as the change it records."""

    operation_id = models.CharField(max_length=36, unique=True)
    binding = models.CharField(max_length=64)
    result = models.TextField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "tavrego_receipts"


class DelegationGrant(models.Model):
    """A short-lived bearer issued to a signed-in browser. Only the token hash is stored, and the
    cookie session ID is encrypted with a key derived from SECRET_KEY."""

    token_hash = models.CharField(max_length=64, unique=True)
    session_hash = models.CharField(max_length=64, db_index=True)
    encrypted_session = models.TextField()
    user_key = models.CharField(max_length=255)
    tenant_id = models.CharField(max_length=400)
    user_id = models.CharField(max_length=400)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "tavrego_delegations"
