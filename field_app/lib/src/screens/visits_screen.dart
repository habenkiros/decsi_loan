import 'package:flutter/material.dart';

import '../l10n.dart';
import '../api.dart';
import '../models.dart';
import '../photos.dart';
import '../progress.dart';
import '../session.dart';
import '../value.dart';
import 'common.dart';
import 'item_screen.dart';
import 'outbox_screen.dart';
import 'settings_screen.dart';

class VisitsScreen extends StatefulWidget {
  const VisitsScreen(this.session, {super.key});

  final Session session;

  @override
  State<VisitsScreen> createState() => _VisitsScreenState();
}

class _VisitsScreenState extends State<VisitsScreen> {
  String _q = '';

  @override
  void initState() {
    super.initState();
    widget.session.refresh();
    recoverLostPhoto(widget.session).then((saved) {
      if (saved && mounted) toast(context, L.of(context).t('photo_recovered'));
    }, onError: (_) {});
  }

  Future<void> _findServer() async {
    final s = widget.session;
    final messenger = ScaffoldMessenger.of(context);
    final text = L.of(context).t('server_not_found');
    if (!await s.findServer(force: true) && mounted) {
      messenger.showSnackBar(SnackBar(content: Text(text)));
    }
  }

  Future<void> _useAddress(String url) async {
    final l = L.of(context);
    widget.session.offeredAddress = null;
    setState(() {});
    final err = await widget.session.moveTo(url);
    if (mounted) toast(context, err ?? l.t('address_changed'));
  }

  Future<void> _connect(Pairing p) async {
    final l = L.of(context);
    widget.session.offered = null;
    final err = await widget.session.pair(p);
    if (mounted) toast(context, err ?? l.t('connected'));
  }

  @override
  Widget build(BuildContext context) {
    final s = widget.session;
    final l = L.of(context);
    return ListenableBuilder(
      listenable: s,
      builder: (context, _) {
        final q = _q.toLowerCase();
        final visits = s.list.visits
            .where((v) => q.isEmpty || '${v.loanCode} ${v.applicant} ${v.branch}'.toLowerCase().contains(q))
            .toList();
        final updated = s.list.fetchedAt.year < 2000
            ? l.t('never_updated')
            : l.t('updated', {'when': ago(context, s.list.fetchedAt)});
        final allItems = [for (final v in s.list.visits) ...v.items];
        final ready = allItems.where((i) => progressFor(i, s.captures, s.list.fetchedAt).done).length;
        return Scaffold(
          appBar: AppBar(
            titleSpacing: 16,
            title: Row(children: [
              ClipRRect(
                  borderRadius: BorderRadius.circular(8),
                  child: Image.asset('assets/logo.png', height: 30, width: 30, fit: BoxFit.cover)),
              const SizedBox(width: 10),
              Text(l.t('visits')),
            ]),
            actions: [
              IconButton(
                  tooltip: l.t('outbox'),
                  onPressed: () => Navigator.push(context, MaterialPageRoute(builder: (_) => OutboxScreen(s))),
                  icon: Badge(
                      isLabelVisible: s.waiting > 0,
                      backgroundColor: brandGold,
                      label: Text('${s.waiting}'),
                      child: const Icon(Icons.outbox_outlined))),
              IconButton(
                  tooltip: l.t('settings'),
                  onPressed: () => Navigator.push(context, MaterialPageRoute(builder: (_) => SettingsScreen(s))),
                  icon: const Icon(Icons.settings_outlined)),
              const SizedBox(width: 4),
            ],
          ),
          body: RefreshIndicator(
            onRefresh: s.refresh,
            child: ListView(padding: const EdgeInsets.only(bottom: 32), children: [
              _Summary(
                name: '${s.me['user'] ?? ''}',
                loans: s.list.visits.length,
                ready: ready,
                items: allItems.length,
                waiting: s.waiting,
                status: updated,
                busy: s.busy,
              ),
              if (s.offered != null)
                Notice(text: l.t('connect_offer'), icon: Icons.link, actions: [
                  TextButton(
                      onPressed: () {
                        s.offered = null;
                        setState(() {});
                      },
                      child: Text(l.t('ignore'))),
                  FilledButton(onPressed: () => _connect(s.offered!), child: Text(l.t('connect'))),
                ]),
              if (s.offeredAddress != null)
                Notice(text: l.t('address_offer', {'url': s.offeredAddress!}), icon: Icons.dns_outlined, actions: [
                  TextButton(
                      onPressed: () {
                        s.offeredAddress = null;
                        setState(() {});
                      },
                      child: Text(l.t('ignore'))),
                  FilledButton(onPressed: () => _useAddress(s.offeredAddress!), child: Text(l.t('use_it'))),
                ]),
              if (s.searching)
                Notice(text: l.t('searching_server'), tone: Tone.busy)
              else if (s.offline)
                Notice(text: l.t('offline'), tone: Tone.warn, icon: Icons.cloud_off_outlined, actions: [
                  if (s.serverId.isNotEmpty) TextButton(onPressed: _findServer, child: Text(l.t('find_server'))),
                  TextButton(onPressed: () => changeAddress(context, s), child: Text(l.t('server_address'))),
                  TextButton(onPressed: s.refresh, child: Text(l.t('refresh'))),
                ]),
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 10, 16, 4),
                child: TextField(
                    decoration: InputDecoration(
                        prefixIcon: const Icon(Icons.search),
                        hintText: l.t('search'),
                        border:
                            OutlineInputBorder(borderRadius: BorderRadius.circular(28), borderSide: BorderSide.none),
                        enabledBorder:
                            OutlineInputBorder(borderRadius: BorderRadius.circular(28), borderSide: BorderSide.none)),
                    onChanged: (v) => setState(() => _q = v)),
              ),
              if (visits.isEmpty)
                EmptyState(
                    icon: q.isEmpty ? Icons.assignment_turned_in_outlined : Icons.search_off,
                    text: q.isEmpty ? l.t('no_visits') : l.t('no_match'))
              else
                SectionTitle(visits.length == 1 ? l.t('loans_1') : l.t('loans_n', {'n': visits.length})),
              for (final v in visits) _VisitCard(s, v),
            ]),
          ),
        );
      },
    );
  }
}

/// Greeting and today's picture: loans, items ready, what waits to be sent.
class _Summary extends StatelessWidget {
  const _Summary({
    required this.name,
    required this.loans,
    required this.ready,
    required this.items,
    required this.waiting,
    required this.status,
    required this.busy,
  });

  final String name;
  final int loans, ready, items, waiting;
  final String status;
  final bool busy;

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final first = name.trim().split(' ').first;
    Widget stat(String value, String label) => Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(value, style: const TextStyle(color: Colors.white, fontSize: 24, fontWeight: FontWeight.w800)),
            Text(label, style: const TextStyle(color: Color(0xFFCFE6D8), fontSize: 12.5)),
          ]),
        );
    return Container(
      margin: const EdgeInsets.fromLTRB(16, 4, 16, 8),
      padding: const EdgeInsets.fromLTRB(18, 16, 18, 14),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(22),
        gradient: const LinearGradient(
            colors: [brandGreen, brandGreenDark], begin: Alignment.topLeft, end: Alignment.bottomRight),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(first.isEmpty ? l.t('hello') : l.t('hello_name', {'name': first}),
            style: const TextStyle(color: Colors.white, fontSize: 18, fontWeight: FontWeight.w700)),
        const SizedBox(height: 14),
        Row(children: [
          stat('$loans', l.t('stat_loans')),
          stat('$ready/$items', l.t('stat_ready')),
          stat('$waiting', l.t('stat_waiting')),
        ]),
        const SizedBox(height: 12),
        Row(children: [
          Icon(waiting > 0 ? Icons.cloud_upload_outlined : Icons.cloud_done_outlined,
              color: const Color(0xFFCFE6D8), size: 16),
          const SizedBox(width: 6),
          Expanded(child: Text(status, style: const TextStyle(color: Color(0xFFCFE6D8), fontSize: 12.5))),
          if (busy)
            const SizedBox(
                width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white)),
        ]),
      ]),
    );
  }
}

class _VisitCard extends StatelessWidget {
  const _VisitCard(this.session, this.visit);

  final Session session;
  final Visit visit;

  @override
  Widget build(BuildContext context) {
    final initials =
        visit.applicant.trim().split(RegExp(r'\s+')).where((w) => w.isNotEmpty).take(2).map((w) => w[0]).join();
    return Card(
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 14, 14, 8),
          child: Row(children: [
            CircleAvatar(
                radius: 22,
                backgroundColor: brandGreenSoft,
                child: Text(initials.toUpperCase(),
                    style: const TextStyle(color: brandGreen, fontWeight: FontWeight.w800))),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(visit.applicant, style: Theme.of(context).textTheme.titleMedium),
                Text([visit.loanCode, visit.branch].where((x) => x.isNotEmpty).join(' · '),
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
              ]),
            ),
            if (visit.collateralType.isNotEmpty) Pill(visit.collateralType),
          ]),
        ),
        const Divider(),
        for (final item in visit.items) _ItemRow(session, item),
        if (_cover(session, visit) case final cov?)
          Padding(padding: const EdgeInsets.fromLTRB(14, 0, 14, 12), child: _CoverLine(cov)),
      ]),
    );
  }
}

Coverage? _cover(Session session, Visit visit) {
  final cov = coverageOf(visit, session.captures, session.list.fetchedAt);
  return (cov == null || cov.pct == null) ? null : cov;
}

/// One line on the loan card: "Covered 165% · min 100%".
class _CoverLine extends StatelessWidget {
  const _CoverLine(this.cov);

  final Coverage cov;

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final ok = cov.enough;
    final color = ok ? brandGreen : const Color(0xFFB26A00);
    return Container(
      key: const Key('loan-coverage'),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(color: ok ? brandGreenSoft : warnSoft, borderRadius: BorderRadius.circular(10)),
      child: Row(children: [
        Icon(ok ? Icons.verified_outlined : Icons.warning_amber_rounded, size: 18, color: color),
        const SizedBox(width: 8),
        Expanded(
          child: Text(l.t('covered', {'pct': cov.pct!.toStringAsFixed(0)}),
              style: TextStyle(color: color, fontWeight: FontWeight.w700)),
        ),
        Text(l.t('min_cover', {'pct': cov.minPct.toStringAsFixed(0)}),
            style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
      ]),
    );
  }
}

class _ItemRow extends StatelessWidget {
  const _ItemRow(this.session, this.item);

  final Session session;
  final FieldItem item;

  @override
  Widget build(BuildContext context) {
    final p = progressFor(item, session.captures, session.list.fetchedAt);
    final photos = p.checks.firstWhere((c) => c.key == 'photos');
    final gps = p.checks.firstWhere((c) => c.key == 'site_gps');
    final boq = p.checks.where((c) => c.key == 'boq').firstOrNull;
    final value = p.checks.where((c) => c.key == 'value').firstOrNull;
    final l = L.of(context);
    final icon = switch (item.kind) {
      'building' => Icons.home_work_outlined,
      'land' => Icons.landscape_outlined,
      _ => Icons.local_shipping_outlined,
    };
    return InkWell(
      onTap: () => Navigator.push(context, MaterialPageRoute(builder: (_) => ItemScreen(session, item))),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 10, 8, 10),
        child: Row(children: [
          Ring(done: p.okCount, total: p.checks.length),
          const SizedBox(width: 12),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Icon(icon, size: 16, color: inkSoft),
                const SizedBox(width: 6),
                Expanded(child: Text(item.label, style: const TextStyle(fontWeight: FontWeight.w600))),
              ]),
              const SizedBox(height: 6),
              Wrap(spacing: 6, runSpacing: 6, children: [
                gps.ok ? Pill.ok(l.t('gps_short')) : Pill.todo(l.t('gps_short'), icon: Icons.location_off_outlined),
                photos.ok
                    ? Pill.ok('${l.t('photos')} ${photos.detail}')
                    : Pill.todo('${l.t('photos')} ${photos.detail}', icon: Icons.photo_camera_outlined),
                if (boq != null) boq.ok ? Pill.ok(l.t('boq')) : Pill.todo(l.t('boq'), icon: Icons.calculate_outlined),
                if (value != null)
                  value.ok ? Pill.ok(l.t('value')) : Pill.todo(l.t('value'), icon: Icons.payments_outlined),
                if (p.waitingOnPhone > 0) Pill.warn(l.t('waiting_n', {'n': p.waitingOnPhone}), icon: Icons.schedule),
                if (p.inReview > 0)
                  Pill.warn('${p.inReview} ${l.t('st_review').toLowerCase()}', icon: Icons.rate_review_outlined),
                if (p.refused > 0) Pill.bad('${p.refused} ${l.t('st_refused').toLowerCase()}', icon: Icons.block),
              ]),
            ]),
          ),
          const Icon(Icons.chevron_right, color: Color(0xFFB5C2BA)),
        ]),
      ),
    );
  }
}
