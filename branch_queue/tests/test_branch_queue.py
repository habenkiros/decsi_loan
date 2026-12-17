"""Branch customer queue: tickets, order, appointments, desk actions, eligibility, reports."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applicant_portal.models import ApplicantMessageOutbox
from branch_queue import services
from branch_queue.models import QueueTicket
from loans.models import Branch, CollateralType, District, LoanCategory, LoanRequest

User = get_user_model()


def _next_open_day():
    day = timezone.localdate() + timedelta(days=1)
    while day.weekday() == 6:
        day += timedelta(days=1)
    return day


@override_settings(QUEUE_OPEN_HOUR=0, QUEUE_CLOSE_HOUR=24, DECSI_CUSTOMER_FORCE_MOCK=True)
class BranchQueueTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name='Q Dist')
        self.branch = Branch.objects.create(name='Q Branch', district=self.district)
        self.other = Branch.objects.create(name='Q Other', district=self.district)
        self.cat = LoanCategory.objects.create(name='Q Agriculture')
        self.lo = User.objects.create_user(
            username='q_lo', password='x', role='loan_officer',
            phone_number='0911600001', branch=self.branch, district=self.district,
        )
        self.other_lo = User.objects.create_user(
            username='q_lo2', password='x', role='loan_officer',
            phone_number='0911600002', branch=self.other, district=self.district,
        )

    def _join(self, name, phone, **kw):
        ticket, err = services.join_queue(branch=kw.pop('branch', self.branch), customer_name=name,
                                          phone_number=phone, **kw)
        self.assertEqual(err, '')
        return ticket

    # ---------------------------------------------------------------- numbering & order

    def test_numbers_position_and_priority(self):
        a = self._join('Abebe', '0911000001')
        b = self._join('Bekele', '0911000002')
        c = self._join('Chaltu', '0911000003')
        self.assertEqual([a.number, b.number, c.number], [1, 2, 3])
        self.assertEqual(a.ticket_code, 'A-001')
        self.assertEqual([services.position(t) for t in (a, b, c)], [1, 2, 3])
        self.assertEqual(services.estimated_wait_minutes(c), 2 * services.default_service_minutes())

        ok, _ = services.set_priority(c, on=True, reason='Elderly')
        self.assertTrue(ok)
        self.assertEqual(services.position(c), 1)
        self.assertEqual(services.position(a), 2)
        ok, msg = services.set_priority(b, on=True, reason='')
        self.assertFalse(ok)

        # Other branch has its own numbering.
        x = self._join('Other', '0911000009', branch=self.other)
        self.assertEqual(x.number, 1)

    def test_same_phone_reuses_open_ticket(self):
        a = self._join('Abebe', '0911000001')
        again = self._join('Abebe', '0911000001')
        self.assertEqual(a.pk, again.pk)
        services.mark_no_show(a, reason='Left')
        fresh = self._join('Abebe', '0911000001')
        self.assertNotEqual(fresh.pk, a.pk)
        self.assertEqual(fresh.number, 2)

    def test_rejects_bad_phone(self):
        ticket, err = services.join_queue(branch=self.branch, customer_name='X', phone_number='12345')
        self.assertIsNone(ticket)
        self.assertIn('mobile', err)

    @override_settings(QUEUE_OPEN_HOUR=0, QUEUE_CLOSE_HOUR=0)
    def test_online_join_closed_outside_hours(self):
        ticket, err = services.join_queue(
            branch=self.branch, customer_name='Late', phone_number='0911000001',
            channel=QueueTicket.CHANNEL_ONLINE,
        )
        self.assertIsNone(ticket)
        self.assertIn('appointment', err)

    # ---------------------------------------------------------------- desk flow & SMS

    def test_call_serve_done_and_sms(self):
        a = self._join('Abebe', '0911000001')
        b = self._join('Bekele', '0911000002')
        c = self._join('Chaltu', '0911000003')
        self.assertTrue(ApplicantMessageOutbox.objects.filter(recipient='0911000001').exists())

        called, msg = services.call_next(self.branch, self.lo, desk='Desk 2')
        self.assertEqual(called.pk, a.pk)
        a.refresh_from_db()
        self.assertEqual(a.status, QueueTicket.STATUS_CALLED)
        self.assertEqual(a.desk, 'Desk 2')
        self.assertTrue(ApplicantMessageOutbox.objects.filter(recipient='0911000001', body__contains='Desk 2').exists())
        # Next two in line get the "almost your turn" SMS once.
        b.refresh_from_db(); c.refresh_from_db()
        self.assertTrue(b.near_turn_notified and c.near_turn_notified)

        ok, _ = services.complete_ticket(a, outcome='')
        self.assertFalse(ok)
        services.start_serving(a, self.lo)
        ok, _ = services.complete_ticket(a, outcome=QueueTicket.OUTCOME_ADVISED)
        self.assertTrue(ok)
        a.refresh_from_db()
        self.assertEqual(a.status, QueueTicket.STATUS_DONE)
        self.assertIsNotNone(a.completed_at)

        services.call_next(self.branch, self.lo)
        b.refresh_from_db()
        services.return_to_line(b)
        b.refresh_from_db()
        self.assertEqual(services.position(b), 1)
        ok, _ = services.mark_no_show(b, reason='Did not come when called')
        self.assertTrue(ok)
        ok, _ = services.complete_ticket(b, outcome=QueueTicket.OUTCOME_ADVISED)
        self.assertFalse(ok)

    def test_average_service_time_learns(self):
        now = timezone.now()
        for i in range(6):
            QueueTicket.objects.create(
                branch=self.branch, service_date=timezone.localdate(), number=100 + i,
                customer_name=f'Past {i}', phone_number='0911999999', status=QueueTicket.STATUS_DONE,
                served_at=now - timedelta(minutes=30), completed_at=now - timedelta(minutes=10),
            )
        self.assertEqual(services.average_service_minutes(self.branch), 20)

    # ---------------------------------------------------------------- appointments

    def test_appointment_booking_check_in_and_capacity(self):
        day = _next_open_day()
        when = timezone.make_aware(datetime.combine(day, time(10, 0)))
        t = self._join('Booked', '0911000011', appointment_at=when, channel=QueueTicket.CHANNEL_ONLINE)
        self.assertEqual(t.status, QueueTicket.STATUS_BOOKED)
        self.assertEqual(t.service_date, day)
        self.assertEqual(t.ticket_code, 'B-001')
        self.assertIsNone(t.checked_in_at)

        with self.settings(QUEUE_SLOT_CAPACITY=2):
            self._join('Booked 2', '0911000012', appointment_at=when)
            ticket, err = services.join_queue(
                branch=self.branch, customer_name='Booked 3', phone_number='0911000013', appointment_at=when,
            )
            self.assertIsNone(ticket)
            self.assertIn('fully booked', err)
            self.assertNotIn(time(10, 0), services.available_slots(self.branch, day))

        odd = timezone.make_aware(datetime.combine(day, time(10, 7)))
        ticket, err = services.join_queue(
            branch=self.branch, customer_name='Odd', phone_number='0911000014', appointment_at=odd,
        )
        self.assertIsNone(ticket)

        ok, msg = services.check_in(t)
        self.assertFalse(ok)  # not today
        QueueTicket.objects.filter(pk=t.pk).update(service_date=timezone.localdate())
        t.refresh_from_db()
        ok, _ = services.check_in(t)
        self.assertTrue(ok)
        self.assertEqual(t.status, QueueTicket.STATUS_WAITING)

    # ---------------------------------------------------------------- eligibility

    def test_eligibility_flags(self):
        coll = CollateralType.objects.create(name='Q Coll')
        base = dict(amount_requested=Decimal('10000'), reason='x', category=self.cat, branch=self.branch,
                    collateral=coll, applicant_name='Hist')
        new = self._join('New Person', '0911000021')
        self.assertEqual(new.eligibility, '')
        self.assertEqual(services.check_eligibility(new), QueueTicket.ELIG_NEW)

        LoanRequest.objects.create(loan_request_id='LR-Q-1', phone_number='0911000022',
                                   disbursement_status=LoanRequest.DISBURSE_DISBURSED, **base)
        good = self._join('Good Payer', '0911000022')
        self.assertEqual(services.check_eligibility(good), QueueTicket.ELIG_FAST_TRACK)

        LoanRequest.objects.create(loan_request_id='LR-Q-2', phone_number='0911000023',
                                   disbursement_status=LoanRequest.DISBURSE_DISBURSED,
                                   arrears_status=LoanRequest.ARREARS_60, **base)
        late = self._join('Late Payer', '+251911000023')
        self.assertEqual(services.check_eligibility(late), QueueTicket.ELIG_ADVISORY)
        self.assertTrue(any('arrears' in r for r in late.eligibility_detail['reasons']))

        # Customer number given at join: checked automatically against core banking (mock).
        cbs = self._join('CBS Customer', '0911000024', customer_number='1000123')
        self.assertIn(cbs.eligibility, (QueueTicket.ELIG_EXISTING, QueueTicket.ELIG_NEW))
        self.assertIsNotNone(cbs.eligibility_checked_at)

    # ---------------------------------------------------------------- public pages

    def test_public_join_and_status_pages(self):
        resp = self.client.get(reverse('branch_queue:join'))
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post(reverse('branch_queue:join'), {
            'district': self.district.pk, 'branch': self.branch.pk, 'category': self.cat.pk,
            'customer_name': 'Web Joiner', 'phone_number': '0911000031', 'when': 'now',
        })
        ticket = QueueTicket.objects.get(phone_number='0911000031')
        self.assertEqual(ticket.channel, QueueTicket.CHANNEL_ONLINE)
        self.assertRedirects(resp, reverse('branch_queue:ticket_status', args=[ticket.public_token]))

        resp = self.client.get(reverse('branch_queue:ticket_status', args=[ticket.public_token]))
        self.assertContains(resp, ticket.ticket_code)
        data = self.client.get(
            reverse('branch_queue:ticket_status', args=[ticket.public_token]), {'format': 'json'},
        ).json()
        self.assertEqual(data['position'], 1)

        resp = self.client.post(reverse('branch_queue:ticket_status', args=[ticket.public_token]), {'action': 'cancel'})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, QueueTicket.STATUS_CANCELLED)

    def test_public_join_rejects_branch_outside_district(self):
        d2 = District.objects.create(name='Q Dist 2')
        resp = self.client.post(reverse('branch_queue:join'), {
            'district': d2.pk, 'branch': self.branch.pk,
            'customer_name': 'Wrong', 'phone_number': '0911000032', 'when': 'now',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(QueueTicket.objects.filter(phone_number='0911000032').exists())

    def test_slots_endpoint(self):
        day = _next_open_day()
        data = self.client.get(reverse('branch_queue:slots'), {'branch': self.branch.pk, 'date': day.isoformat()}).json()
        self.assertIn('10:00', data['slots'])
        data = self.client.get(reverse('branch_queue:slots'), {'branch': self.branch.pk, 'date': '2000-01-01'}).json()
        self.assertEqual(data['slots'], [])

    # ---------------------------------------------------------------- staff pages

    def test_board_walk_in_and_actions(self):
        self.client.force_login(self.lo)
        resp = self.client.get(reverse('branch_queue:board'))
        self.assertEqual(resp.status_code, 200)
        resp = self.client.post(reverse('branch_queue:board'), {
            'branch': self.branch.pk, 'action': 'add_walk_in',
            'w-customer_name': 'Walk In', 'w-phone_number': '0911000041', 'w-category': self.cat.pk,
            'w-priority': 'on', 'w-priority_reason': 'Disability',
        })
        self.assertEqual(resp.status_code, 302)
        t = QueueTicket.objects.get(phone_number='0911000041')
        self.assertEqual(t.created_by, self.lo)
        self.assertTrue(t.priority)
        resp = self.client.get(reverse('branch_queue:board'))
        self.assertContains(resp, 'Walk In')

        self.client.post(reverse('branch_queue:board'), {'branch': self.branch.pk, 'action': 'call_next'})
        t.refresh_from_db()
        self.assertEqual(t.status, QueueTicket.STATUS_CALLED)
        self.client.post(reverse('branch_queue:ticket_action', args=[t.pk]), {'action': 'serve'})
        self.client.post(reverse('branch_queue:ticket_action', args=[t.pk]), {'action': 'done', 'outcome': 'docs_missing'})
        t.refresh_from_db()
        self.assertEqual((t.status, t.outcome), (QueueTicket.STATUS_DONE, 'docs_missing'))

    def test_staff_cannot_touch_other_branch(self):
        t = self._join('Other Branch', '0911000051', branch=self.other)
        self.client.force_login(self.lo)
        resp = self.client.post(reverse('branch_queue:ticket_action', args=[t.pk]), {'action': 'no_show'})
        self.assertEqual(resp.status_code, 404)
        t.refresh_from_db()
        self.assertEqual(t.status, QueueTicket.STATUS_WAITING)
        # Branch picker cannot show another branch either.
        resp = self.client.get(reverse('branch_queue:board'), {'branch': self.other.pk})
        self.assertNotContains(resp, 'Other Branch')

    def test_board_needs_login(self):
        resp = self.client.get(reverse('branch_queue:board'))
        self.assertEqual(resp.status_code, 302)

    def test_start_loan_prefills_and_links_ticket(self):
        t = self._join('Loan Seeker', '0911000061', category=self.cat)
        self.client.force_login(self.lo)
        resp = self.client.get(reverse('branch_queue:board'))
        self.assertNotContains(resp, 'Start loan request')
        resp = self.client.post(reverse('branch_queue:ticket_action', args=[t.pk]), {'action': 'start_loan'})
        self.assertRedirects(resp, f"{reverse('branch_queue:board')}?branch={self.branch.pk}", fetch_redirect_response=False)

        bm = User.objects.create_user(
            username='q_bm', password='x', role='branch_manager',
            phone_number='0911600003', branch=self.branch, district=self.district,
        )
        self.client.force_login(bm)
        resp = self.client.post(reverse('branch_queue:ticket_action', args=[t.pk]), {'action': 'start_loan'})
        self.assertRedirects(resp, f"{reverse('create_loan_request')}?queue_ticket={t.pk}", fetch_redirect_response=False)
        resp = self.client.get(resp['Location'])
        self.assertContains(resp, 'Loan Seeker')
        self.assertContains(resp, t.ticket_code)

        loan = LoanRequest.objects.create(
            loan_request_id='LR-Q-9', applicant_name='Loan Seeker', phone_number='0911000061',
            amount_requested=Decimal('1000'), reason='x', category=self.cat, branch=self.branch,
            collateral=CollateralType.objects.create(name='Q Coll 2'),
        )
        services.start_serving(t, self.lo)
        ok, _ = services.complete_ticket(t, outcome=QueueTicket.OUTCOME_LOAN_STARTED, loan_request=loan)
        self.assertTrue(ok)
        self.assertEqual(loan.queue_tickets.get().pk, t.pk)

    def test_report_and_csv_export(self):
        a = self._join('Abebe', '0911000071', category=self.cat)
        services.call_next(self.branch, self.lo)
        a.refresh_from_db()
        services.complete_ticket(a, outcome=QueueTicket.OUTCOME_ADVISED)
        services.mark_no_show(self._join('Gone', '0911000072'), reason='Phone unreachable')
        self._join('Elsewhere', '0911000073', branch=self.other)

        stats = services.summary([self.branch], timezone.localdate(), timezone.localdate())
        self.assertEqual((stats['total'], stats['served'], stats['no_show']), (2, 1, 1))

        self.client.force_login(self.lo)
        resp = self.client.get(reverse('branch_queue:report'))
        self.assertEqual(resp.status_code, 200)
        resp = self.client.get(reverse('branch_queue:report'), {'export': 'csv'})
        self.assertEqual(resp['Content-Type'], 'text/csv')
        body = resp.content.decode()
        self.assertIn('Abebe', body)
        self.assertIn('Gone', body)
        self.assertNotIn('Elsewhere', body)  # other branch is not in this officer's scope

    # ---------------------------------------------------------------- page layout

    def test_board_keeps_secondary_row_actions_in_a_menu(self):
        waiting = self._join('Abebe', '0911000101')
        self.client.force_login(self.lo)
        html = self.client.get(reverse('branch_queue:board')).content.decode()
        self.assertIn('class="row-menu"', html)
        self.assertIn(f'id="prio-{waiting.pk}"', html)  # priority reason field has a label
        self.assertIn(f'<label for="prio-{waiting.pk}">', html)
        self.assertIn('Remove from line', html)
        self.assertNotIn('btn-gray', html)

    def test_report_shows_figures(self):
        self._join('Abebe', '0911000102')
        self.client.force_login(self.lo)
        html = self.client.get(reverse('branch_queue:report')).content.decode()
        self.assertIn('class="kpi-figure"', html)
        self.assertIn('Time with officer', html)

    # ---------------------------------------------------------------- gap plan phase 2

    def test_move_up_and_down_changes_place_and_wait(self):
        from branch_queue.models import QueueTicketEvent

        a = self._join('Abebe', '0911000201')
        b = self._join('Bekele', '0911000202')
        c = self._join('Chaltu', '0911000203')
        ok, msg = services.move_in_line(c, self.lo, up=True)
        self.assertTrue(ok, msg)
        self.assertEqual([services.position(t) for t in (a, b, c)], [1, 3, 2])
        self.assertEqual(services.estimated_wait_minutes(c), services.default_service_minutes())
        ok, _ = services.move_in_line(c, self.lo, up=True)
        self.assertTrue(ok)
        self.assertEqual([t.pk for t in services.waiting_line(self.branch)], [c.pk, a.pk, b.pk])
        ok, msg = services.move_in_line(c, self.lo, up=True)
        self.assertFalse(ok)
        self.assertIn('already first', msg)
        ok, _ = services.move_in_line(a, self.lo, up=False)
        self.assertTrue(ok)
        self.assertEqual([t.pk for t in services.waiting_line(self.branch)], [c.pk, b.pk, a.pk])
        events = list(QueueTicketEvent.objects.order_by('id'))
        self.assertEqual(
            [(e.ticket_id, e.action, e.from_position, e.to_position, e.user_id) for e in events],
            [
                (c.pk, 'moved_up', 3, 2, self.lo.pk),
                (c.pk, 'moved_up', 2, 1, self.lo.pk),
                (a.pk, 'moved_down', 2, 3, self.lo.pk),
            ],
        )

    def test_moves_do_not_cross_the_priority_group(self):
        a = self._join('Abebe', '0911000211')
        b = self._join('Bekele', '0911000212')
        services.set_priority(b, on=True, reason='Elderly', user=self.lo)
        ok, msg = services.move_in_line(a, self.lo, up=True)
        self.assertFalse(ok)
        self.assertIn('Give priority', msg)
        ok, msg = services.move_in_line(b, self.lo, up=False)
        self.assertFalse(ok)
        self.assertIn('Remove priority', msg)
        self.assertEqual(b.events.get().action, 'priority_on')

    def test_same_arrival_time_still_swaps(self):
        a = self._join('Abebe', '0911000221')
        b = self._join('Bekele', '0911000222')
        QueueTicket.objects.filter(pk__in=[a.pk, b.pk]).update(checked_in_at=a.checked_in_at)
        b.refresh_from_db()
        ok, _ = services.move_in_line(b, self.lo, up=True)
        self.assertTrue(ok)
        self.assertEqual([t.pk for t in services.waiting_line(self.branch)], [b.pk, a.pk])

    def test_no_show_needs_reason_and_is_logged(self):
        a = self._join('Abebe', '0911000231')
        ok, msg = services.mark_no_show(a, reason='  ')
        self.assertFalse(ok)
        a.refresh_from_db()
        self.assertEqual(a.status, QueueTicket.STATUS_WAITING)
        ok, _ = services.mark_no_show(a, reason='Left before being called', user=self.lo)
        self.assertTrue(ok)
        a.refresh_from_db()
        self.assertEqual((a.status, a.no_show_reason), (QueueTicket.STATUS_NO_SHOW, 'Left before being called'))
        self.assertFalse(services.waiting_line(self.branch).exists())
        event = a.events.get()
        self.assertEqual((event.action, event.user, event.from_position), ('no_show', self.lo, 1))

    def test_board_reorder_no_show_filter_and_history(self):
        a = self._join('Abebe', '0911000241')
        b = self._join('Bekele', '0911000242')
        self.client.force_login(self.lo)
        url = lambda t: reverse('branch_queue:ticket_action', args=[t.pk])
        self.client.post(url(b), {'action': 'move_up'})
        self.assertEqual(services.position(b), 1)
        # No reason: refused, still waiting
        self.client.post(url(a), {'action': 'no_show'})
        a.refresh_from_db()
        self.assertEqual(a.status, QueueTicket.STATUS_WAITING)
        self.client.post(url(a), {'action': 'no_show', 'reason': 'Phone unreachable'})
        a.refresh_from_db()
        self.assertEqual(a.status, QueueTicket.STATUS_NO_SHOW)

        html = self.client.get(reverse('branch_queue:board')).content.decode()
        self.assertIn('Changes today', html)
        self.assertIn('Moved up', html)
        self.assertIn('Phone unreachable', html)
        self.assertIn('aria-label="Move', html)
        self.assertIn('list="no-show-reasons"', html)
        only_no_show = self.client.get(reverse('branch_queue:board'), {'finished': 'no_show'})
        self.assertEqual([t.pk for t in only_no_show.context['finished']], [a.pk])
        done_only = self.client.get(reverse('branch_queue:board'), {'finished': 'done'})
        self.assertEqual(list(done_only.context['finished']), [])

        report = self.client.get(reverse('branch_queue:report'))
        self.assertContains(report, 'No-show reasons')
        self.assertContains(report, 'Changes to the line')
        csv_text = self.client.get(reverse('branch_queue:report'), {'export': 'csv'}).content.decode()
        self.assertIn('No-show reason', csv_text.splitlines()[0])
        self.assertIn('Phone unreachable', csv_text)
        self.assertIn('Moved up by', csv_text)
