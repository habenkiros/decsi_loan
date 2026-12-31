"""Core: keep the link to the external front running (docker service `front-sync`)."""

import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from frontlink import roles
from frontlink.client import FrontClient, configured
from frontlink.worker import refresh_health, run_cycle


class Command(BaseCommand):
    help = 'Collect work from the external front and send it messages (CREDITNEXA_ROLE=core).'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='One round, then stop.')
        parser.add_argument('--wait', type=int, default=25, help='Seconds the front may hold a pull open.')

    def handle(self, *args, once=False, wait=25, **options):
        if not roles.is_core():
            raise CommandError('Runs only with CREDITNEXA_ROLE=core.')
        if not configured():
            raise CommandError('Set FRONTLINK_URL and FRONTLINK_SECRET (32+ characters).')
        client = FrontClient()
        cache = {}
        health_every = 300
        last_health = 0.0
        backoff = 1
        while True:
            close_old_connections()  # a long-running loop must not keep a dead DB connection
            if time.monotonic() - last_health > health_every:
                refresh_health(client)
                last_health = time.monotonic()
            out = run_cycle(client, wait=0 if once else wait, state_cache=cache)
            if once:
                self.stdout.write(str(out))
                return
            if out.get('error'):
                self.stderr.write(f"Front link: {out['error']} (retry in {backoff}s)")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
            else:
                backoff = 1
