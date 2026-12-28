from django.apps import AppConfig


class ApplicantPortalConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'applicant_portal'
    verbose_name = 'Applicant digital apply'

    def ready(self):
        from django.contrib.auth.signals import user_logged_in

        from applicant_portal.language import remember_staff_language

        user_logged_in.connect(remember_staff_language, dispatch_uid='decsi_remember_staff_language')
