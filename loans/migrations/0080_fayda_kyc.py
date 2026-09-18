from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('loans', '0079_sla_notification_kinds'),
    ]

    operations = [
        migrations.AddField(
            model_name='loanrequest',
            name='fayda_fin',
            field=models.CharField(
                blank=True,
                db_index=True,
                default='',
                help_text='Fayda Identification Number (12-digit national ID).',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='loanrequest',
            name='fayda_kyc_snapshot',
            field=models.JSONField(
                blank=True,
                help_text='Verified Fayda eKYC subset (name, DOB, gender, phone, address).',
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='loanrequest',
            name='fayda_status',
            field=models.CharField(
                choices=[
                    ('none', 'Not verified'),
                    ('pending', 'OTP pending'),
                    ('verified', 'Fayda verified'),
                    ('failed', 'Fayda failed'),
                    ('mismatch', 'Mismatch vs CBS'),
                ],
                db_index=True,
                default='none',
                help_text='National ID eKYC status from Fayda / NIDP.',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='loanrequest',
            name='fayda_verified_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='loanapplicationdocumenttype',
            name='enable_external_id',
            field=models.BooleanField(
                default=False,
                help_text='Run Fayda National ID / core-banking verification when FIN or TIN is on the file.',
            ),
        ),
        migrations.AlterField(
            model_name='loanapplicationdocumenttype',
            name='identity_match_fields',
            field=models.CharField(
                blank=True,
                default='applicant_name,phone_number,tin_number',
                help_text='Comma-separated fields to verify in the document: applicant_name, phone_number, tin_number, business_name, fayda_fin.',
                max_length=255,
            ),
        ),
    ]
