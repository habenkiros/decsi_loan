"""Hourly: remind Digital Apply applicants about missing documents."""
from django.core.management.base import BaseCommand

from applicant_portal.reminders import send_due_reminders


class Command(BaseCommand):
    help = 'Email / SMS applicants whose unfinished application is missing documents.'

    def handle(self, *args, **options):
        sent = send_due_reminders()
        self.stdout.write(f'Missing-document reminders sent: {sent}')
