from django.db import models


class Project(models.Model):
    id = models.CharField(max_length=50, primary_key=True)
    name = models.CharField(max_length=80)
    tenant = models.CharField(max_length=50)
    revision = models.IntegerField()
