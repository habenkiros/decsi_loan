# POA parties at registration + lat/lon on legal papers.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('loans', '0080_fayda_kyc'),
    ]

    operations = [
        migrations.AddField(
            model_name='loanrequest',
            name='poa_grantor_name',
            field=models.CharField(
                blank=True,
                help_text='POA grantor (collateral owner) captured at registration.',
                max_length=255,
            ),
        ),
        migrations.AddField(
            model_name='loanrequest',
            name='poa_attorney_name',
            field=models.CharField(
                blank=True,
                help_text='Attorney-in-fact named in the POA (often the borrower).',
                max_length=255,
            ),
        ),
        migrations.AddField(
            model_name='loancollaterallegaldocument',
            name='gps_lat',
            field=models.DecimalField(
                blank=True,
                decimal_places=8,
                help_text='Latitude of the pledged property (typed or device GPS).',
                max_digits=12,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='loancollaterallegaldocument',
            name='gps_lon',
            field=models.DecimalField(
                blank=True,
                decimal_places=8,
                help_text='Longitude of the pledged property (typed or device GPS).',
                max_digits=12,
                null=True,
            ),
        ),
    ]
