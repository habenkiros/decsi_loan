from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from loans.daily_digest import send_daily_digests, send_digest


class Command(BaseCommand):
    help = 'Send the daily "waiting on you" digest now (normally sent by tick_sla_alerts each morning).'

    def add_arguments(self, parser):
        parser.add_argument('--user', help='Only this username (always sends, even if already sent today).')
        parser.add_argument('--force', action='store_true',
                            help='Send to everyone now, ignoring the send hour, days and today\'s log.')

    def handle(self, *args, **opts):
        if opts['user']:
            user = get_user_model().objects.filter(username=opts['user'], is_active=True).first()
            if not user:
                raise CommandError(f"No active user {opts['user']!r}.")
            self.stdout.write(f"{user.username}: {send_digest(user, force=True)}")
            return
        counts = send_daily_digests(force=opts['force'])
        self.stdout.write(f"sent={counts['sent']} nothing_to_send={counts['empty']} already_sent={counts['already']}")
