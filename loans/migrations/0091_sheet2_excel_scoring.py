from django.db import migrations, models


def merge_record_keeping(apps, schema_editor):
    """The Excel has one "Record keeping and asset management" factor; the app had two.

    Keep asset_management. Where only the old record_keeping row was filled in, move its
    rating and notes across first, then drop every record_keeping row.
    """
    Factor = apps.get_model('loans', 'AppraisalQualitativeFactor')
    for old in Factor.objects.filter(factor_key='record_keeping'):
        keep = Factor.objects.filter(appraisal_id=old.appraisal_id, factor_key='asset_management').first()
        if keep is None:
            old.factor_key = 'asset_management'
            old.factor_name = 'Record keeping and asset management'
            old.save(update_fields=['factor_key', 'factor_name'])
            continue
        changed = []
        if not (keep.rating or '').strip() and (old.rating or '').strip():
            keep.rating = old.rating
            changed.append('rating')
        if not (keep.notes or '').strip() and (old.notes or '').strip():
            keep.notes = old.notes
            changed.append('notes')
        if changed:
            keep.save(update_fields=changed)
        old.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('loans', '0090_superadmin_flags'),
    ]

    operations = [
        migrations.AddField(
            model_name='loanappraisal',
            name='credit_history_score',
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=6, null=True,
                help_text='Sheet 2 credit history points from loan statuses (capped at 10; computed).',
            ),
        ),
        migrations.RunPython(merge_record_keeping, migrations.RunPython.noop),
    ]
