# Identity fields + GPS source for general collateral registration.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('collateral', '0014_dossier_exported_event'),
    ]

    operations = [
        migrations.AddField(
            model_name='building',
            name='owner_name',
            field=models.CharField(blank=True, help_text='Registered owner. If pledged via POA, this is the grantor.', max_length=255),
        ),
        migrations.AddField(
            model_name='building',
            name='title_or_parcel_ref',
            field=models.CharField(blank=True, help_text='Title deed, municipal, or certificate number.', max_length=160),
        ),
        migrations.AddField(
            model_name='building',
            name='kebele_or_site',
            field=models.CharField(blank=True, help_text='Kebele / site description.', max_length=255),
        ),
        migrations.AddField(
            model_name='building',
            name='site_gps_source',
            field=models.CharField(
                blank=True,
                choices=[('', 'Not set'), ('device', 'Device GPS'), ('manual', 'Typed latitude / longitude'), ('map', 'Map pin')],
                default='',
                help_text='How site coordinates were recorded (device, typed lat/lon, or map).',
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name='landvaluation',
            name='owner_name',
            field=models.CharField(blank=True, help_text='Registered owner. If pledged via POA, this is the grantor.', max_length=255),
        ),
        migrations.AddField(
            model_name='landvaluation',
            name='title_or_parcel_ref',
            field=models.CharField(blank=True, help_text='Plot / parcel / holding / title deed number.', max_length=160),
        ),
        migrations.AddField(
            model_name='landvaluation',
            name='kebele_or_site',
            field=models.CharField(blank=True, help_text='Kebele / site description.', max_length=255),
        ),
        migrations.AddField(
            model_name='landvaluation',
            name='site_gps_source',
            field=models.CharField(
                blank=True,
                choices=[('', 'Not set'), ('device', 'Device GPS'), ('manual', 'Typed latitude / longitude'), ('map', 'Map pin')],
                default='',
                help_text='How site coordinates were recorded (device, typed lat/lon, or map).',
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name='othercollateralitem',
            name='owner_name',
            field=models.CharField(blank=True, help_text='Registered owner. If pledged via POA, this is the grantor.', max_length=255),
        ),
        migrations.AddField(
            model_name='othercollateralitem',
            name='title_or_parcel_ref',
            field=models.CharField(blank=True, help_text='Libre / logbook / registration certificate number.', max_length=160),
        ),
        migrations.AddField(
            model_name='othercollateralitem',
            name='kebele_or_site',
            field=models.CharField(blank=True, help_text='Yard / kebele / where the asset is kept.', max_length=255),
        ),
        migrations.AddField(
            model_name='othercollateralitem',
            name='site_gps_source',
            field=models.CharField(
                blank=True,
                choices=[('', 'Not set'), ('device', 'Device GPS'), ('manual', 'Typed latitude / longitude'), ('map', 'Map pin')],
                default='',
                help_text='How site coordinates were recorded (device, typed lat/lon, or map).',
                max_length=16,
            ),
        ),
    ]
