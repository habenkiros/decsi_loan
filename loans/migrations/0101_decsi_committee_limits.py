"""Set DECSI's approval limits on the four standard committee levels.

DECSI (Dec 2026): branch approves up to 1 million birr, district up to
2 million, head office (credit department) up to 4 million, management above.
Every loan starts at the branch; each level joins once the amount is above the
previous level's limit, so a loan reaching management has passed head office.

Levels are matched by key; anything else (extra levels, members, votes) is left
alone. A maximum is cleared, because it would let larger loans skip the level.
"""
from decimal import Decimal

from django.db import migrations

LIMITS = {
    'branch': None,
    'district': Decimal('1000000.01'),
    'head_office': Decimal('2000000.01'),
    'management': Decimal('4000000.01'),
}


def apply_limits(apps, schema_editor):
    Level = apps.get_model('loans', 'ApprovalCommitteeLevel')
    for key, minimum in LIMITS.items():
        Level.objects.filter(key=key).update(min_loan_amount=minimum, max_loan_amount=None)


class Migration(migrations.Migration):

    dependencies = [
        ('loans', '0100_staff_access_hours'),
    ]

    operations = [
        migrations.RunPython(apply_limits, migrations.RunPython.noop),
    ]
