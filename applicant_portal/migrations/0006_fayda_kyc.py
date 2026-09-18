from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('applicant_portal', '0005_alter_applicantportalsettings_require_customer_lookup'),
    ]

    operations = [
        migrations.AddField(
            model_name='applicantaccount',
            name='fayda_fin',
            field=models.CharField(
                blank=True,
                db_index=True,
                default='',
                help_text='Verified Fayda Identification Number.',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='applicantaccount',
            name='fayda_kyc_snapshot',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Verified Fayda eKYC subset from Digital Apply registration.',
            ),
        ),
        migrations.AddField(
            model_name='applicantaccount',
            name='fayda_status',
            field=models.CharField(
                blank=True,
                default='none',
                help_text='none / pending / verified / failed / mismatch.',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='applicantaccount',
            name='fayda_verified_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='applicantportalsettings',
            name='require_fayda_kyc',
            field=models.BooleanField(
                default=False,
                help_text='If on, Digital Apply registration requires a verified Fayda National ID (FIN + OTP).',
            ),
        ),
    ]
