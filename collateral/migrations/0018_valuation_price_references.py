from django.db import migrations, models


def backfill(apps, schema_editor):
    """Copy the band figures for records whose band still exists; older bands are gone already."""
    Record = apps.get_model('collateral', 'CollateralValuationRecord')
    Band = apps.get_model('partners', 'MarketPriceBand')
    for rec in Record.objects.exclude(market_band_ids=[]).filter(price_references={}):
        band = Band.objects.filter(pk__in=rec.market_band_ids).first()
        if band is None:
            continue
        rec.price_references = {'band': {
            'id': band.pk, 'place': '', 'asset_class': band.asset_class, 'item': band.item_key or '',
            'unit': band.unit or '',
            'median': str(band.median_price) if band.median_price is not None else None,
            'p25': str(band.p25_price) if band.p25_price is not None else None,
            'p75': str(band.p75_price) if band.p75_price is not None else None,
            'samples': band.sample_count, 'window_days': band.window_days,
            'last_observed': band.last_observed_at.isoformat() if band.last_observed_at else None,
        }, 'comparables': []}
        rec.save(update_fields=['price_references'])


class Migration(migrations.Migration):

    dependencies = [
        ('collateral', '0017_photo_uploaded_at'),
        ('partners', '0006_livestock_asset'),
    ]

    operations = [
        migrations.AddField(
            model_name='collateralvaluationrecord',
            name='price_references',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
