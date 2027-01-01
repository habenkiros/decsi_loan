import 'package:flutter/material.dart';
import 'package:geolocator/geolocator.dart';

import '../device.dart';
import '../l10n.dart';
import '../models.dart';
import '../photos.dart';
import '../progress.dart';
import '../session.dart';
import '../boq.dart' show money;
import '../value.dart';
import 'common.dart';
import 'boq_screen.dart';
import 'details_screen.dart';
import 'site_screen.dart';
import 'value_screen.dart';

class ItemScreen extends StatefulWidget {
  const ItemScreen(this.session, this.item, {super.key});

  final Session session;
  final FieldItem item;

  @override
  State<ItemScreen> createState() => _ItemScreenState();
}

class _ItemScreenState extends State<ItemScreen> {
  bool _busy = false; // a photo or note is being taken: ignore more taps

  Session get session => widget.session;

  /// Always the item as on the latest visit list, not the copy this screen was opened with.
  FieldItem get item => session.current(widget.item);

  Future<void> _once(Future<void> Function() action) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      await action();
    } catch (e) {
      if (mounted) toast(context, L.of(context).t('failed', {'why': '$e'}));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    return ListenableBuilder(
      listenable: session,
      builder: (context, _) {
        final item = this.item;
        final mine = session.captures.where((c) => c.subjectKind == item.kind && c.subjectId == item.id).toList()
          ..sort((a, b) => b.capturedAt.compareTo(a.capturedAt));
        final p = progressFor(item, session.captures, session.list.fetchedAt);
        Check? check(String key) => p.checks.where((c) => c.key == key).firstOrNull;
        final gps = check('site_gps')!, photos = check('photos')!, details = check('details')!;
        final types = check('photo_types'), boq = check('boq'), value = check('value');
        final worth =
            value == null ? null : valueOf(item.kind, latestValue(item, session.captures, session.list.fetchedAt));
        String gpsStatus() =>
            gps.detail == 'in CreditNexa' ? l.t('in_creditnexa') : (gps.ok ? l.t('on_phone') : l.t('not_yet'));
        final photoStatus = [
          photos.detail,
          if (types != null && !types.ok) l.t('missing', {'what': types.detail.replaceAll(',', ', ')}),
        ].join(' · ');
        void open(Widget screen) => Navigator.push(context, MaterialPageRoute(builder: (_) => screen));
        final tiles = <Widget>[
          ActionTile(
              icon: Icons.my_location,
              title: l.t('mark_site'),
              status: gpsStatus(),
              done: gps.ok,
              onTap: _busy ? null : () => open(SiteScreen(session, item))),
          ActionTile(
              icon: Icons.photo_camera_outlined,
              title: l.t('take_photo'),
              status: photoStatus,
              done: photos.ok && (types?.ok ?? true),
              busy: _busy,
              onTap: _busy ? null : () => _once(() => _photo(context))),
          ActionTile(
              icon: Icons.edit_note,
              title: l.t('fill_details'),
              status: details.ok ? l.t('done') : l.t('not_yet'),
              done: details.ok,
              onTap: _busy ? null : () => open(DetailsScreen(session, item))),
          if (boq != null)
            ActionTile(
                key: const Key('open-boq'),
                icon: Icons.calculate_outlined,
                title: l.t('boq'),
                status: boq.ok ? l.t('done') : l.t('not_yet'),
                done: boq.ok,
                onTap: _busy ? null : () => open(BoqScreen(session, item))),
          if (value != null)
            ActionTile(
                key: const Key('open-value'),
                icon: Icons.payments_outlined,
                title: l.t('value'),
                status: worth != null ? 'ETB ${money(worth)}' : l.t('not_yet'),
                done: value.ok,
                onTap: _busy ? null : () => open(ValueScreen(session, item))),
          ActionTile(
              icon: Icons.sticky_note_2_outlined,
              title: l.t('add_note'),
              status: l.t('optional'),
              onTap: _busy ? null : () => _once(() => _note(context))),
        ];
        return Scaffold(
          appBar: AppBar(title: Text(item.label)),
          body: ListView(padding: const EdgeInsets.only(bottom: 32), children: [
            Card(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Row(children: [
                  Ring(done: p.okCount, total: p.checks.length, size: 58),
                  const SizedBox(width: 16),
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text(item.loan.applicant, style: Theme.of(context).textTheme.titleMedium),
                      Text([item.loan.loanCode, item.loan.branch].where((x) => x.isNotEmpty).join(' · '),
                          style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
                      const SizedBox(height: 6),
                      Text(p.done ? l.t('item_ready') : l.t('steps_done', {'n': p.okCount, 'of': p.checks.length}),
                          style: TextStyle(color: p.done ? brandGreen : inkSoft, fontWeight: FontWeight.w600)),
                    ]),
                  ),
                ]),
              ),
            ),
            SectionTitle(l.t('on_site')),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16),
              child: LayoutBuilder(builder: (context, box) {
                final perRow = box.maxWidth > 560 ? 3 : 2;
                return Column(children: [
                  for (var i = 0; i < tiles.length; i += perRow)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 10),
                      child: IntrinsicHeight(
                        child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                          for (var j = i; j < i + perRow; j++) ...[
                            if (j > i) const SizedBox(width: 10),
                            Expanded(child: j < tiles.length ? tiles[j] : const SizedBox()),
                          ],
                        ]),
                      ),
                    ),
                ]);
              }),
            ),
            if (mine.isNotEmpty) ...[
              SectionTitle(l.t('captures')),
              Padding(
                padding: const EdgeInsets.fromLTRB(20, 0, 20, 6),
                child: Text(l.t('retry_hint'), style: Theme.of(context).textTheme.bodySmall?.copyWith(color: inkSoft)),
              ),
              Card(
                child: Column(children: [
                  for (final c in mine)
                    Dismissible(
                      key: ValueKey(c.clientUid),
                      direction: c.finished ? DismissDirection.endToStart : DismissDirection.none,
                      onDismissed: (_) => session.remove(c),
                      background: Container(
                          color: dangerSoft,
                          alignment: Alignment.centerRight,
                          padding: const EdgeInsets.only(right: 20),
                          child: const Icon(Icons.delete_outline, color: Color(0xFFB3261E))),
                      child: StatusLine(c),
                    ),
                ]),
              ),
            ],
          ]),
        );
      },
    );
  }

  Future<void> _photo(BuildContext context) async {
    final l = L.of(context);
    final form = session.list.form(item.kind);
    final types = [for (final t in (form['photo_types'] as List? ?? [])) Map<String, dynamic>.from(t)];
    final missing = missingPhotoTypes(item, session.captures, session.list.fetchedAt);
    types.sort((a, b) => (missing.contains(a['value']) ? 0 : 1).compareTo(missing.contains(b['value']) ? 0 : 1));
    final type = await showModalBottomSheet<String>(
      context: context,
      builder: (_) => ListView(shrinkWrap: true, children: [
        ListTile(title: Text(l.t('photo_type'))),
        for (final t in types)
          ListTile(
            title: Text('${t['label']}'),
            trailing: missing.contains(t['value']) ? const Icon(Icons.priority_high, color: Colors.orange) : null,
            onTap: () => Navigator.pop(context, '${t['value']}'),
          ),
      ]),
    );
    if (type == null || !context.mounted) return;
    final problem = await locationProblem();
    Position? pos;
    if (problem == null) pos = await quickPosition();
    if (!context.mounted) return;
    final fields = <String, dynamic>{'photo_type': type};
    if (pos != null) {
      fields.addAll({
        'lat': pos.latitude.toStringAsFixed(6),
        'lon': pos.longitude.toStringAsFixed(6),
        'accuracy_m': pos.accuracy.toStringAsFixed(1)
      });
    }
    final weak = pos == null || pos.accuracy > session.list.weakGpsThreshold;
    if (weak && item.kind != 'other') {
      final note = await _attest(context, pos);
      if (note == null) return;
      fields.addAll({'weak_ack': true, 'attestation_note': note});
    }
    final saved = await capturePhoto(session, item, fields);
    if (saved && context.mounted) toast(context, l.t('saved'));
  }

  Future<String?> _attest(BuildContext context, Position? pos) {
    final l = L.of(context);
    final ctl = TextEditingController();
    var tried = false;
    return showDialog<String>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setInner) => AlertDialog(
          title: Text(pos == null ? l.t('waiting_fix') : l.t('gps_weak', {'m': session.list.weakGpsThreshold.round()})),
          content: Column(mainAxisSize: MainAxisSize.min, children: [
            Text(l.t('weak_ack')),
            TextField(
                controller: ctl,
                maxLines: 3,
                onChanged: (_) => setInner(() {}),
                decoration: InputDecoration(
                    hintText: l.t('weak_note'),
                    helperText: l.t('note_min', {'n': ctl.text.trim().length}),
                    errorText:
                        tried && ctl.text.trim().length < 10 ? l.t('note_min', {'n': ctl.text.trim().length}) : null)),
          ]),
          actions: [
            TextButton(onPressed: () => Navigator.pop(ctx), child: Text(l.t('cancel'))),
            FilledButton(
                onPressed: () {
                  if (ctl.text.trim().length >= 10) {
                    Navigator.pop(ctx, ctl.text.trim());
                  } else {
                    setInner(() => tried = true);
                  }
                },
                child: Text(l.t('save'))),
          ],
        ),
      ),
    );
  }

  Future<void> _note(BuildContext context) async {
    final l = L.of(context);
    final ctl = TextEditingController();
    final text = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(l.t('note')),
        content: TextField(controller: ctl, maxLines: 5, decoration: InputDecoration(hintText: l.t('note_hint'))),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: Text(l.t('cancel'))),
          FilledButton(onPressed: () => Navigator.pop(ctx, ctl.text.trim()), child: Text(l.t('save'))),
        ],
      ),
    );
    if (text == null || text.isEmpty) return;
    await session.add(item: item, kind: 'note', fields: {'text': text});
    if (context.mounted) toast(context, l.t('saved'));
  }
}
