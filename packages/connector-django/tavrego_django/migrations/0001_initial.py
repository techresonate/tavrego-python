from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Receipt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("operation_id", models.CharField(max_length=36, unique=True)),
                ("binding", models.CharField(max_length=64)),
                ("result", models.TextField(null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"db_table": "tavrego_receipts"},
        ),
        migrations.CreateModel(
            name="DelegationGrant",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("token_hash", models.CharField(max_length=64, unique=True)),
                ("session_hash", models.CharField(db_index=True, max_length=64)),
                ("encrypted_session", models.TextField()),
                ("user_key", models.CharField(max_length=255)),
                ("tenant_id", models.CharField(max_length=400)),
                ("user_id", models.CharField(max_length=400)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"db_table": "tavrego_delegations"},
        ),
    ]
