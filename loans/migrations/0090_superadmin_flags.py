"""Super Administrators created from the Users screen never got Django's superuser and
staff flags, so they could not open the admin screens. Give them those flags."""

from django.db import migrations


def grant(apps, schema_editor):
    User = apps.get_model('loans', 'CustomUser')
    User.objects.filter(role='superadmin').exclude(is_superuser=True, is_staff=True).update(
        is_superuser=True, is_staff=True,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('loans', '0089_cbs_manual_booking_status'),
    ]

    operations = [
        migrations.RunPython(grant, migrations.RunPython.noop),
    ]
