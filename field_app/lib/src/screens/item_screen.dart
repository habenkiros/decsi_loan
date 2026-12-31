import 'package:flutter/material.dart';
import 'package:geolocator/geolocator.dart';

import '../device.dart';
import '../l10n.dart';
import '../models.dart';
import '../photos.dart';
import '../progress.dart';
import '../session.dart';
import 'common.dart';
import 'details_screen.dart';
import 'site_screen.dart';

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
        return Scaffold(
          appBar: AppBar(title: Text(item.label)),
          body: ListView(padding: const EdgeInsets.only(bottom: 24), children: [
            ListTile(
                title: Text('${item.loan.loanCode} · ${item.loan.applicant}'),
                subtitle: Text(item.loan.branch)),
            for (final c in p.checks) _CheckRow(c),
            const Divider(),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12),
              child: Wrap(spacing: 8, runSpacing: 8, children: [
                FilledButton.icon(
                    onPressed: _busy
                        ? null
                        : () => Navigator.push(
                            context, MaterialPageRoute(builder: (_) => SiteScreen(session, item))),
                    icon: const Icon(Icons.my_location),
                    label: Text(l.t('mark_site'))),
                FilledButton.icon(
                    onPressed: _busy ? null : () => _once(() => _photo(context)),
                    icon: _busy
                        ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))
                        : const Icon(Icons.photo_camera),
                    label: Text(l.t('take_photo'))),
                OutlinedButton.icon(
                    onPressed: _busy
                        ? null
                        : () => Navigator.push(
                            context, MaterialPageRoute(builder: (_) => DetailsScreen(session, item))),
                    icon: const Icon(Icons.edit_note),
                    label: Text(l.t('fill_details'))),
                OutlinedButton.icon(
                    onPressed: _busy ? null : () => _once(() => _note(context)),
                    icon: const Icon(Icons.sticky_note_2),
                    label: Text(l.t('add_note'))),
              ]),
            ),
            if (mine.isNotEmpty) ...[
              const Divider(),
              ListTile(title: Text(l.t('captures')), subtitle: Text(l.t('retry_hint'))),
              for (final c in mine)
                Dismissible(
                  key: ValueKey(c.clientUid),
                  direction: c.finished ? DismissDirection.endToStart : DismissDirection.none,
                  onDismissed: (_) => session.remove(c),
                  background: Container(color: Colors.red.shade100),
                  child: StatusLine(c),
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
      fields.addAll({'lat': pos.latitude.toStringAsFixed(6), 'lon': pos.longitude.toStringAsFixed(6),
        'accuracy_m': pos.accuracy.toStringAsFixed(1)});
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
                    errorText: tried && ctl.text.trim().length < 10 ? l.t('note_min', {'n': ctl.text.trim().length}) : null)),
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

class _CheckRow extends StatelessWidget {
  const _CheckRow(this.check);

  final Check check;

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final detail = switch (check.key) {
      'site_gps' => check.detail == 'in CreditNexa' ? l.t('in_creditnexa') : (check.ok ? l.t('on_phone') : ''),
      'photo_types' => check.ok ? '' : l.t('missing', {'what': check.detail.replaceAll(',', ', ')}),
      _ => check.detail,
    };
    return ListTile(
      dense: true,
      leading: Icon(check.ok ? Icons.check_circle : Icons.cancel, color: check.ok ? brandGreen : Colors.red.shade300),
      title: Text(l.t(check.key)),
      trailing: Text(detail),
    );
  }
}
