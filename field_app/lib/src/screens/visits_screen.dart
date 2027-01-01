import 'package:flutter/material.dart';

import '../l10n.dart';
import '../api.dart';
import '../models.dart';
import '../photos.dart';
import '../progress.dart';
import '../session.dart';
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
        return Scaffold(
          appBar: AppBar(title: Text(l.t('visits')), actions: [
            IconButton(
                tooltip: l.t('outbox'),
                onPressed: () => Navigator.push(context, MaterialPageRoute(builder: (_) => OutboxScreen(s))),
                icon: Badge(
                    isLabelVisible: s.waiting > 0, label: Text('${s.waiting}'), child: const Icon(Icons.outbox))),
            IconButton(
                tooltip: l.t('settings'),
                onPressed: () => Navigator.push(context, MaterialPageRoute(builder: (_) => SettingsScreen(s))),
                icon: const Icon(Icons.settings)),
          ]),
          body: RefreshIndicator(
            onRefresh: s.refresh,
            child: ListView(children: [
              if (s.offered != null)
                MaterialBanner(content: Text(l.t('connect_offer')), leading: const Icon(Icons.link), actions: [
                  TextButton(
                      onPressed: () {
                        s.offered = null;
                        setState(() {});
                      },
                      child: Text(l.t('ignore'))),
                  FilledButton(onPressed: () => _connect(s.offered!), child: Text(l.t('connect'))),
                ]),
              if (s.offeredAddress != null)
                MaterialBanner(
                    content: Text(l.t('address_offer', {'url': s.offeredAddress!})),
                    leading: const Icon(Icons.dns),
                    actions: [
                      TextButton(
                          onPressed: () {
                            s.offeredAddress = null;
                            setState(() {});
                          },
                          child: Text(l.t('ignore'))),
                      FilledButton(onPressed: () => _useAddress(s.offeredAddress!), child: Text(l.t('use_it'))),
                    ]),
              if (s.offline)
                MaterialBanner(content: Text(l.t('offline')), leading: const Icon(Icons.cloud_off), actions: [
                  TextButton(onPressed: () => changeAddress(context, s), child: Text(l.t('server_address'))),
                  TextButton(onPressed: s.refresh, child: Text(l.t('refresh'))),
                ]),
              Padding(
                padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
                child: TextField(
                    decoration: InputDecoration(prefixIcon: const Icon(Icons.search), hintText: l.t('search')),
                    onChanged: (v) => setState(() => _q = v)),
              ),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
                child: Text(
                    '$updated · ${s.waiting > 0 ? l.t('waiting_n', {'n': s.waiting}) : l.t('all_sent')}'
                    '${s.busy ? ' …' : ''}',
                    style: Theme.of(context).textTheme.bodySmall),
              ),
              if (visits.isEmpty) Padding(padding: const EdgeInsets.all(24), child: Text(l.t('no_visits'))),
              for (final v in visits) _VisitCard(s, v),
            ]),
          ),
        );
      },
    );
  }
}

class _VisitCard extends StatelessWidget {
  const _VisitCard(this.session, this.visit);

  final Session session;
  final Visit visit;

  @override
  Widget build(BuildContext context) {
    return Card(
      margin: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        ListTile(
          title: Text('${visit.loanCode} · ${visit.applicant}'),
          subtitle: Text([visit.branch, visit.collateralType].where((x) => x.isNotEmpty).join(' · ')),
        ),
        for (final item in visit.items) _ItemRow(session, item),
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
    final l = L.of(context);
    return ListTile(
      leading: Icon(p.done ? Icons.check_circle : Icons.radio_button_unchecked,
          color: p.done ? brandGreen : Colors.grey),
      title: Text(item.label),
      subtitle: Text([
        '${l.t('site_gps')} ${gps.ok ? '✓' : '✗'}',
        '${l.t('photos')} ${photos.detail}',
        if (p.waitingOnPhone > 0) l.t('waiting_n', {'n': p.waitingOnPhone}),
        if (p.inReview > 0) '${p.inReview} ${l.t('st_review').toLowerCase()}',
        if (p.refused > 0) '${p.refused} ${l.t('st_refused').toLowerCase()}',
      ].join(' · ')),
      trailing: const Icon(Icons.chevron_right),
      onTap: () => Navigator.push(context, MaterialPageRoute(builder: (_) => ItemScreen(session, item))),
    );
  }
}
