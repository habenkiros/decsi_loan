import 'package:flutter/material.dart';

import '../l10n.dart';
import '../models.dart';
import '../session.dart';
import 'common.dart';

class OutboxScreen extends StatelessWidget {
  const OutboxScreen(this.session, {super.key});

  final Session session;

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    return ListenableBuilder(
      listenable: session,
      builder: (context, _) {
        final rows = [...session.captures]..sort((a, b) {
            final pa = Status.pending.contains(a.status) ? 0 : 1;
            final pb = Status.pending.contains(b.status) ? 0 : 1;
            return pa != pb ? pa.compareTo(pb) : b.capturedAt.compareTo(a.capturedAt);
          });
        return Scaffold(
          appBar: AppBar(title: Text(l.t('outbox'))),
          floatingActionButton: session.waiting > 0
              ? FloatingActionButton.extended(
                  onPressed: session.busy ? null : session.refresh,
                  icon: const Icon(Icons.send),
                  label: Text(l.t('send_now')))
              : null,
          body: ListView(padding: const EdgeInsets.only(bottom: 96), children: [
            if (session.offline) Notice(text: l.t('offline'), tone: Tone.warn, icon: Icons.cloud_off_outlined),
            if (rows.isEmpty)
              EmptyState(icon: Icons.cloud_done_outlined, text: l.t('all_sent'))
            else
              SectionTitle(session.waiting > 0 ? l.t('waiting_n', {'n': session.waiting}) : l.t('all_sent')),
            for (final c in rows)
              Card(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Padding(
                      padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
                      child: Text(c.label,
                          style: Theme.of(context).textTheme.labelMedium?.copyWith(color: inkSoft))),
                  StatusLine(c),
                ]),
              ),
          ]),
        );
      },
    );
  }
}
