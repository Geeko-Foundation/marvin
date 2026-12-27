from django.apps import AppConfig


class TspConfig(AppConfig):
    """Travel Support Program (TSP) application configuration."""

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'tsp'

    def ready(self):
        """Register the deployment checks."""
        from tsp import checks  # noqa: F401
