"""Reset a staff user's two-factor sign-in from the server.

For a user who can no longer get a code (phone lost, authenticator app removed) when no
other Super Administrator can reset it from the Users screen:

    docker compose -f docker-compose.prod.yml exec web python manage.py reset_mfa <username>
"""

from django.core.management.base import BaseCommand, CommandError

from loans.auth_views import reset_mfa
from loans.models import CustomUser, SecurityAuditLog
from loans.security import log_security_event


class Command(BaseCommand):
    help = "Turn off a user's two-factor sign-in and forget their authenticator."

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, username, **options):
        user = CustomUser.objects.filter(username__iexact=username.strip()).first()
        if not user:
            raise CommandError(f'No user named "{username}".')
        if not user.mfa_enabled and not user.mfa_secret_encrypted:
            self.stdout.write(f'Two-factor sign-in is already off for {user.username}.')
            return
        reset_mfa(user)
        log_security_event(
            SecurityAuditLog.EVT_MFA_DISABLED,
            user=user,
            username=user.username,
            detail={'reset_by': 'manage.py reset_mfa'},
        )
        self.stdout.write(self.style.SUCCESS(
            f'Two-factor sign-in reset for {user.username}. They can sign in with their password now.'
        ))
