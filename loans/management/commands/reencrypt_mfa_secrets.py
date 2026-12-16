"""Move stored MFA secrets to a new SECRET_KEY during key rotation.

Usage (app stopped, new SECRET_KEY already in .env):

    OLD_SECRET_KEY='…previous key…' python manage.py reencrypt_mfa_secrets          # dry run
    OLD_SECRET_KEY='…previous key…' python manage.py reencrypt_mfa_secrets --apply  # write

The old key is read from an environment variable only, so it never lands in shell
history or process listings as an argument. Remove it from the environment afterwards.
"""

import os

from django.core.management.base import BaseCommand, CommandError

from loans.security import reencrypt_mfa_secrets


class Command(BaseCommand):
    help = 'Re-encrypt MFA secrets from the previous SECRET_KEY to the current one (dry run unless --apply).'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write the changes. Without it, only report.')
        parser.add_argument(
            '--old-key-env', default='OLD_SECRET_KEY',
            help='Name of the environment variable holding the previous SECRET_KEY (default OLD_SECRET_KEY).',
        )

    def handle(self, *args, **opts):
        env_name = opts['old_key_env']
        old_key = os.environ.get(env_name, '')
        if not old_key:
            raise CommandError(f'Set the previous SECRET_KEY in the {env_name} environment variable.')
        try:
            r = reencrypt_mfa_secrets(old_key, apply=opts['apply'])
        except (ValueError, RuntimeError) as exc:
            raise CommandError(str(exc))

        mode = 'APPLIED' if r['applied'] else 'DRY RUN (nothing written; add --apply)'
        self.stdout.write(mode)
        self.stdout.write(f"  users with an MFA secret : {r['checked']}")
        self.stdout.write(f"  re-encrypted from old key: {r['reencrypted']}")
        self.stdout.write(f"  already on new key       : {r['already_new']}")
        self.stdout.write(f"  legacy plaintext secured : {r['plaintext']}")
        self.stdout.write(f"  unreadable               : {r['unreadable']}")
        if r['unreadable']:
            self.stdout.write(self.style.WARNING(
                'Unreadable with both keys (check OLD_SECRET_KEY; otherwise these users must set up MFA again): '
                + ', '.join(r['unreadable_users'])
            ))
        elif r['applied']:
            self.stdout.write(self.style.SUCCESS('Done. Remove the old key from the environment now.'))
