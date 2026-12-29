import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


REPO_ROOT = Path(__file__).resolve().parents[3]
KIT_PYTHONPATH = os.pathsep.join([
    str(REPO_ROOT / "packages" / "connector-python"),
    str(REPO_ROOT / "packages" / "connector-django"),
])


def write_project(root: Path, app_name: str, *, package_init: bool = True, single_file: bool = False, app_first: bool = False) -> None:
    (root / "manage.py").write_text(
        textwrap.dedent("""\
            #!/usr/bin/env python3
            import os
            import sys

            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mysite.settings")
            from django.core.management import execute_from_command_line

            execute_from_command_line(sys.argv)
        """),
        encoding="utf-8",
    )
    mysite = root / "mysite"
    mysite.mkdir()
    (mysite / "__init__.py").write_text("", encoding="utf-8")
    installed_apps = [
        "django.contrib.auth",
        "django.contrib.contenttypes",
        "django.contrib.sessions",
    ]
    if not single_file and app_first:
        installed_apps.append(app_name)
    installed_apps.append("tavrego_django")
    if not single_file and not app_first:
        installed_apps.append(app_name)
    (mysite / "settings.py").write_text(
        textwrap.dedent(f"""\
            SECRET_KEY = "test-secret-key-" + "x" * 40
            DEBUG = False
            USE_TZ = True
            ROOT_URLCONF = "mysite.urls"
            DATABASES = {{"default": {{"ENGINE": "django.db.backends.sqlite3", "NAME": str({str(root / "db.sqlite3")!r})}}}}
            INSTALLED_APPS = {installed_apps!r}
            MIDDLEWARE = [
                "django.contrib.sessions.middleware.SessionMiddleware",
                "django.middleware.csrf.CsrfViewMiddleware",
                "django.contrib.auth.middleware.AuthenticationMiddleware",
            ]
            DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
            TAVREGO_APP_ID = "demo"
            TAVREGO_ENVIRONMENT = "development"
            TAVREGO_CONNECTOR_KEY = "k" * 64
            TAVREGO_ALLOWED_ORIGINS = ["http://127.0.0.1:8000"]
        """),
        encoding="utf-8",
    )
    (mysite / "urls.py").write_text(
        textwrap.dedent("""\
            from django.urls import include, path

            urlpatterns = [
                path("api/tavrego/", include("tavrego_django.urls")),
            ]
        """),
        encoding="utf-8",
    )
    if single_file:
        (root / f"{app_name}.py").write_text("# local module shadowing package\n", encoding="utf-8")
        return

    app_dir = root / app_name
    app_dir.mkdir()
    if package_init:
        (app_dir / "__init__.py").write_text("", encoding="utf-8")
    (app_dir / "tavrego.py").write_text(
        textwrap.dedent("""\
            from tavrego_django import Scope, object_schema, tavrego

            @tavrego.resolve_delegation
            def scope(user):
                return Scope("tenant-1", f"user-{user.pk}")

            empty = object_schema({})
            output = object_schema({"items": {"type": "array", "items": {"type": "string"}}})

            (tavrego.action("items.list")
             .description("List visible items.")
             .input(empty)
             .output(output)
             .preconditions(empty)
             .authorize(lambda user, data: True)
             .preview(lambda user, data: {"summary": "List items.", "before": {"items": []}, "after": {"items": []}, "preconditions": {}})
             .verify(lambda user, data, receipt: {"items": []}))
        """),
        encoding="utf-8",
    )


# Runs manage.py as if the tavrego_connector kit were not installed. Every import finder
# reports the kit as absent, so Python raises its own ModuleNotFoundError and
# importlib.util.find_spec returns None, exactly as in an environment without the kit.
WITHOUT_CONNECTOR_KIT = textwrap.dedent("""\
    import importlib.util, runpy, sys

    class WithoutKit:
        def __init__(self, finder):
            self.finder = finder

        def find_spec(self, name, path=None, target=None):
            if name == "tavrego_connector" or name.startswith("tavrego_connector."):
                return None
            find = getattr(self.finder, "find_spec", None)
            return find(name, path, target) if find else None

        def __getattr__(self, attribute):
            return getattr(self.finder, attribute)

    sys.modules.pop("tavrego_connector", None)
    sys.meta_path[:] = [WithoutKit(finder) for finder in sys.meta_path]
    assert importlib.util.find_spec("tavrego_connector") is None
    sys.argv = ["manage.py", *sys.argv[1:]]
    runpy.run_path("manage.py", run_name="__main__")
""")


def run_manage(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("DJANGO_SETTINGS_MODULE", None)
    env["PYTHONPATH"] = KIT_PYTHONPATH
    return subprocess.run(
        [sys.executable, "manage.py", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


class DjangoPackageClashTests(unittest.TestCase):
    def test_clashing_local_app_fails_startup_with_clear_fix(self):
        for app_first in (False, True):
            with self.subTest(app_first=app_first), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                write_project(root, "tavrego_connector", app_first=app_first)
                result = run_manage(root, "check")
                self.assertNotEqual(result.returncode, 0)
                output = result.stderr + result.stdout
                self.assertIn("ImproperlyConfigured", output)
                self.assertIn("tavrego_connector", output)
                self.assertIn("assistant", output)
                self.assertNotIn("No module named 'tavrego_connector.core'", output)

    def test_missing_connector_kit_keeps_module_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_project(root, "assistant")
            env = os.environ.copy()
            env.pop("DJANGO_SETTINGS_MODULE", None)
            env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "connector-django")
            # The kit may be installed in this Python (for example an example's .venv),
            # so hide it from the import system to reproduce a project without it.
            result = subprocess.run(
                [sys.executable, "-c", WITHOUT_CONNECTOR_KIT, "check"],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(result.returncode, 0)
            output = result.stderr + result.stdout
            self.assertIn("ModuleNotFoundError: No module named 'tavrego_connector'", output)
            self.assertNotIn("ImproperlyConfigured", output)

    def test_clashing_namespace_dir_and_module_file_fail_with_clear_fix(self):
        for kwargs in ({"package_init": False}, {"single_file": True}):
            with self.subTest(**kwargs), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                write_project(root, "tavrego_connector", **kwargs)
                result = run_manage(root, "check")
                self.assertNotEqual(result.returncode, 0)
                output = result.stderr + result.stdout
                self.assertIn("ImproperlyConfigured", output)
                self.assertIn("tavrego_connector", output)
                self.assertIn("assistant", output)
                self.assertNotIn("No module named 'tavrego_connector.core'", output)

    def test_app_label_alone_does_not_shadow_the_python_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_project(root, "assistant")
            (root / "assistant" / "apps.py").write_text(
                "from django.apps import AppConfig\n"
                "class AssistantConfig(AppConfig):\n"
                "    name = 'assistant'\n"
                "    label = 'tavrego_connector'\n",
                encoding="utf-8",
            )
            result = run_manage(root, "check")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_non_clashing_assistant_app_starts_and_serves_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_project(root, "assistant")
            check = run_manage(root, "check")
            self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
            self.assertIn("System check identified no issues", check.stdout)

            probe = textwrap.dedent("""\
                import json, os, django
                os.environ["DJANGO_SETTINGS_MODULE"] = "mysite.settings"
                django.setup()
                from django.test import Client
                response = Client().get("/api/tavrego/connector/manifest", HTTP_X_CONNECTOR_KEY="k" * 64)
                assert response.status_code == 200, response.content
                payload = json.loads(response.content.decode())
                ids = [action["id"] for action in payload["actions"]]
                assert ids == ["items.list"], ids
                print("MANIFEST_OK", ids)
            """)
            env = os.environ.copy()
            env["PYTHONPATH"] = KIT_PYTHONPATH
            run = subprocess.run(
                [sys.executable, "-c", probe],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            self.assertIn("MANIFEST_OK ['items.list']", run.stdout)
