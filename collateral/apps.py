from django.apps import AppConfig


class CollateralConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'collateral'
    verbose_name = 'Collateral Valuation'

    def ready(self):
        from collateral.photo_integrity import connect_signals

        connect_signals()
