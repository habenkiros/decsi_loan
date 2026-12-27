"""Model signals for the loans app."""
from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender='loans.LoanRequest', dispatch_uid='loan_age_stage_clock')
def update_loan_stage_clock(sender, instance, raw=False, **kwargs):
    """Restart the stage clock and write the stage history when a loan moves on (loan age)."""
    if raw:
        return
    from loans.loan_age import sync_engineering_event, sync_stage_clock

    try:
        if not sync_stage_clock(instance):
            sync_engineering_event(instance)  # valuation runs alongside the main stage
    except Exception:  # never block a save over an alert clock
        import logging
        logging.getLogger(__name__).exception('stage clock update failed for loan %s', instance.pk)
