"""Model signals for the loans app."""
from django.db.models.signals import post_save
from django.dispatch import receiver


@receiver(post_save, sender='loans.LoanRequest', dispatch_uid='loan_age_stage_clock')
def update_loan_stage_clock(sender, instance, raw=False, **kwargs):
    """Restart the loan's stage clock when it moves to another stage (loan age alerts)."""
    if raw:
        return
    from loans.loan_age import sync_stage_clock

    try:
        sync_stage_clock(instance)
    except Exception:  # never block a save over an alert clock
        import logging
        logging.getLogger(__name__).exception('stage clock update failed for loan %s', instance.pk)
