"""Livestock collateral: register animals, compute a depreciated value, record how it was accepted."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from collateral.governance import block_if_collateral_locked, collateral_is_locked, log_collateral_event
from collateral.models import (
    LIVESTOCK_CONDITION_FACTORS,
    LIVESTOCK_SPECIES,
    CollateralValuationRecord,
    LivestockCollateral,
)
from collateral.valuation_method import (
    FORMULA_LIVESTOCK,
    override_needed,
    record_valuation,
    records_for,
    suggest_livestock_price,
)
from collateral.views import _can_access_collateral, _collateral_eligible_loans, _require_collateral_edit, _view_locked


class LivestockForm(forms.ModelForm):
    estimated_value = forms.DecimalField(
        label='Accepted value (ETB)', required=False, min_value=Decimal('0'), max_digits=20, decimal_places=2,
        help_text='Leave blank to accept the computed value.',
    )

    class Meta:
        model = LivestockCollateral
        fields = [
            'species', 'head_count', 'average_age_years', 'condition', 'unit_price_etb',
            'estimated_value', 'override_reason', 'identification', 'owner_name', 'kebele_or_site', 'notes',
        ]
        labels = {'override_reason': 'Reason for changing the suggested value'}
        widgets = {'notes': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, suggestion_lookup=None, **kwargs):
        self.suggestion_lookup = suggestion_lookup
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            field.widget.attrs.setdefault('class', 'form-control')
        self.fields['head_count'].widget.attrs['min'] = 1
        self.fields['unit_price_etb'].widget.attrs.update({'inputmode': 'decimal', 'min': 0})
        self.fields['average_age_years'].widget.attrs.update({'step': '0.5', 'min': 0})
        self.suggestion = None
        self.suggested_total = None

    def clean_head_count(self):
        n = self.cleaned_data.get('head_count') or 0
        if n < 1:
            raise forms.ValidationError('Enter at least one animal.')
        return n

    def clean(self):
        data = super().clean()
        species = data.get('species')
        if not species or self.errors:
            return data
        probe = LivestockCollateral(
            species=species, head_count=data.get('head_count') or 0,
            average_age_years=data.get('average_age_years'), condition=data.get('condition') or 'good',
            unit_price_etb=data.get('unit_price_etb') or Decimal('0'),
        )
        computed = probe.compute()
        if not computed:
            self.add_error('unit_price_etb', 'Enter the price per head.')
            return data
        final = data.get('estimated_value')
        if final in (None, ''):
            final = computed
        data['estimated_value'] = final
        self.suggestion = self.suggestion_lookup(species) if self.suggestion_lookup else None
        if self.suggestion and self.suggestion.get('value'):
            self.suggested_total = (
                Decimal(probe.head_count) * self.suggestion['value'] * probe.age_factor * probe.condition_factor
            ).quantize(Decimal('0.01'))
        reference = self.suggested_total if self.suggested_total else computed
        reason = (data.get('override_reason') or '').strip()
        if override_needed(reference, final) and len(reason) < 5:
            self.add_error(
                'override_reason',
                f'The accepted value differs from the suggested {reference:,.2f} ETB by more than policy allows. '
                'Say why (e.g. breed, market day prices).',
            )
        return data


def _loan_or_404(user, loan_request_id):
    return get_object_or_404(_collateral_eligible_loans(user), pk=loan_request_id)


def _species_payload():
    return {
        key: {'label': label, 'prime_from': str(a), 'prime_to': str(b), 'decline': str(d)}
        for key, (label, a, b, d) in LIVESTOCK_SPECIES.items()
    }


def _render_form(request, loan, form, item=None):
    species = (form['species'].value() or (item.species if item else '')) or ''
    suggestion = suggest_livestock_price(loan, species) if species else None
    return render(request, 'collateral/livestock_form.html', {
        'loan_request': loan,
        'form': form,
        'item': item,
        'locked': collateral_is_locked(loan),
        'suggestion': suggestion,
        'species_data': _species_payload(),
        'condition_factors': {k: str(v) for k, v in LIVESTOCK_CONDITION_FACTORS.items()},
        'records': records_for(loan, CollateralValuationRecord.ASSET_LIVESTOCK, item.pk) if item else [],
    })


def _save(request, loan, form, item=None):
    obj = form.save(commit=False)
    obj.loan_request = loan
    if item is None:
        obj.created_by = request.user
    obj.compute()
    obj.estimated_value = form.cleaned_data['estimated_value']
    obj.save()
    record_valuation(
        loan,
        asset_type=CollateralValuationRecord.ASSET_LIVESTOCK,
        asset_id=obj.pk,
        asset_label=str(obj.get_species_display()),
        formula_version=FORMULA_LIVESTOCK,
        inputs={
            'species': obj.species, 'head_count': obj.head_count,
            'average_age_years': obj.average_age_years, 'condition': obj.condition,
            'price_per_head': obj.unit_price_etb, 'age_factor': obj.age_factor,
            'condition_factor': obj.condition_factor, 'computed_value': obj.computed_value,
            'suggested_price_per_head': (form.suggestion or {}).get('value'),
        },
        suggestion=form.suggestion,
        suggested_value=form.suggested_total or obj.computed_value,
        final_value=obj.estimated_value,
        override_reason=obj.override_reason,
        user=request.user,
    )
    log_collateral_event(
        loan, 'livestock_saved', user=request.user, subject_type='LivestockCollateral', subject_id=obj.pk,
        payload={'species': obj.species, 'head_count': obj.head_count, 'value': str(obj.estimated_value)},
    )
    return obj


@login_required
@user_passes_test(_can_access_collateral)
def livestock_list(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    items = list(LivestockCollateral.objects.filter(loan_request=loan))
    return render(request, 'collateral/livestock_list.html', {
        'loan_request': loan,
        'items': items,
        'total': sum((i.estimated_value or Decimal('0')) for i in items),
        'heads': sum(i.head_count for i in items),
        'locked': _view_locked(request, loan),
    })


@login_required
@user_passes_test(_can_access_collateral)
def livestock_add(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    _require_collateral_edit(request.user, loan)
    lookup = lambda sp: suggest_livestock_price(loan, sp)  # noqa: E731
    if request.method == 'POST':
        blocked = block_if_collateral_locked(request, loan, 'collateral:livestock_list', loan.pk)
        if blocked:
            return blocked
        form = LivestockForm(request.POST, suggestion_lookup=lookup)
        if form.is_valid():
            obj = _save(request, loan, form)
            messages.success(request, f'Added {obj.head_count} × {obj.get_species_display()}.')
            return redirect('collateral:livestock_list', loan_request_id=loan.pk)
    else:
        form = LivestockForm(initial={'species': request.GET.get('species') or 'ox'}, suggestion_lookup=lookup)
    return _render_form(request, loan, form)


@login_required
@user_passes_test(_can_access_collateral)
def livestock_edit(request, item_id):
    item = get_object_or_404(LivestockCollateral.objects.select_related('loan_request'), pk=item_id)
    loan = _loan_or_404(request.user, item.loan_request_id)
    _require_collateral_edit(request.user, loan)
    lookup = lambda sp: suggest_livestock_price(loan, sp)  # noqa: E731
    if request.method == 'POST':
        blocked = block_if_collateral_locked(request, loan, 'collateral:livestock_list', loan.pk)
        if blocked:
            return blocked
        form = LivestockForm(request.POST, instance=item, suggestion_lookup=lookup)
        if form.is_valid():
            _save(request, loan, form, item=item)
            messages.success(request, 'Livestock updated.')
            return redirect('collateral:livestock_list', loan_request_id=loan.pk)
    else:
        form = LivestockForm(instance=item, suggestion_lookup=lookup)
    return _render_form(request, loan, form, item=item)


@login_required
@user_passes_test(_can_access_collateral)
@require_POST
def livestock_delete(request, item_id):
    item = get_object_or_404(LivestockCollateral, pk=item_id)
    loan = _loan_or_404(request.user, item.loan_request_id)
    _require_collateral_edit(request.user, loan)
    blocked = block_if_collateral_locked(request, loan, 'collateral:livestock_list', loan.pk)
    if blocked:
        return blocked
    log_collateral_event(
        loan, 'livestock_removed', user=request.user, subject_type='LivestockCollateral', subject_id=item.pk,
        payload={'species': item.species, 'head_count': item.head_count},
    )
    item.delete()
    messages.success(request, 'Livestock removed.')
    return redirect('collateral:livestock_list', loan_request_id=loan.pk)


@login_required
@user_passes_test(_can_access_collateral)
@require_GET
def livestock_suggest(request, loan_request_id):
    loan = _loan_or_404(request.user, loan_request_id)
    s = suggest_livestock_price(loan, request.GET.get('species') or '')
    return JsonResponse({
        'value': str(s['value']) if s['value'] is not None else '',
        'confidence': s['confidence'], 'source': s['source'], 'note': s['note'],
        'band_low': str(s['band_low'] or ''), 'band_high': str(s['band_high'] or ''),
    })
