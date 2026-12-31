# Tavrego Python kits

Use `tavrego-connector` for the shared Tavrego connector protocol and its
FastAPI and Flask integrations. Use `tavrego-django` to mount connector routes
and store execution receipts in Django.

This repository contains the kits and their tests. The hosted Tavrego platform
is outside its scope. See the [Tavrego documentation](https://docs.tavrego.com).

## Install

```sh
python -m pip install 'tavrego-connector==0.1.0b2'
python -m pip install 'tavrego-django==0.1.0b2'
```

For FastAPI or Flask, install the `fastapi` or `flask` extra on
`tavrego-connector`. Django installs the shared package automatically.

## Mount the Django routes

In your Django project, add `tavrego_django` to `INSTALLED_APPS` and run
`python manage.py migrate`. Include the connector URLs in your root URL configuration.

```python
from django.urls import include, path

urlpatterns = [
    path("api/tavrego/", include("tavrego_django.urls")),
]
```

The [Django guide](https://docs.tavrego.com/connect/django-connector/) covers
the settings and callbacks for your application. See the
[Python connector guide](https://docs.tavrego.com/connect/python-connector/)
for FastAPI and Flask.

## Build and test

Run these commands in a Python 3.14 virtual environment.

```sh
python -m pip install -r requirements-build.txt
python -m pip wheel --no-build-isolation --no-deps --wheel-dir dist ./packages/connector-python ./packages/connector-django
python -m pip install --no-deps -r requirements-test.txt dist/*.whl
python -m pip check
python -m unittest discover -s packages/connector-python/tests
(cd packages/connector-django && python -m django test --settings=tests.settings tests)
```
