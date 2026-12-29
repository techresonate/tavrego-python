from django.apps import AppConfig
from django.utils.module_loading import autodiscover_modules


class TavregoConfig(AppConfig):
    name = "tavrego_django"
    label = "tavrego_django"
    verbose_name = "Tavrego connector"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from django.apps import apps
        from . import _clash_error

        for config in apps.get_app_configs():
            if config.name == "tavrego_connector":
                raise _clash_error(getattr(config, "path", None))
        from . import delegation  # noqa: F401  (connects sign-out revocation)
        # Declarations live in each installed app's tavrego.py, like admin.py.
        autodiscover_modules("tavrego")
