import 'package:flutter/material.dart';

import '../l10n.dart';
import '../models.dart';
import '../session.dart';

export '../theme.dart';
export '../ui.dart';

String ago(BuildContext context, DateTime when) {
  final d = DateTime.now().difference(when);
  if (when.year < 2000) return '';
  if (d.inMinutes < 1) return 'now';
  if (d.inHours < 1) return '${d.inMinutes} min';
  if (d.inDays < 1) return '${d.inHours} h';
  return '${d.inDays} d';
}

Color statusColor(String status) => switch (status) {
      Status.imported => const Color(0xFF2E7D32),
      Status.review => const Color(0xFFB26A00),
      Status.refused => const Color(0xFFC62828),
      _ => const Color(0xFF546E7A),
    };

IconData statusIcon(String status) => switch (status) {
      Status.imported => Icons.cloud_done,
      Status.review => Icons.rate_review,
      Status.refused => Icons.block,
      Status.queued => Icons.cloud_upload,
      Status.receiving => Icons.upload,
      _ => Icons.phone_android,
    };

class StatusLine extends StatelessWidget {
  const StatusLine(this.capture, {super.key});

  final Capture capture;

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final c = capture;
    final kind = switch (c.kind) {
      'site' => l.t('site_gps'),
      'photo' => '${l.t('photos')}${c.photoType.isNotEmpty ? ' · ${c.photoType}' : ''}',
      'details' => l.t('details'),
      'boq' => l.t('boq'),
      'value' => l.t('value'),
      _ => l.t('note'),
    };
    final progress =
        c.status == Status.receiving && c.photoSize > 0 ? ' ${(100 * c.received / c.photoSize).round()}%' : '';
    return ListTile(
      leading: Container(
        width: 38,
        height: 38,
        decoration: BoxDecoration(color: statusColor(c.status).withValues(alpha: 0.12), shape: BoxShape.circle),
        child: Icon(statusIcon(c.status), color: statusColor(c.status), size: 20),
      ),
      title: Text(kind, style: const TextStyle(fontWeight: FontWeight.w600)),
      subtitle: Text([
        '${l.t('st_${c.status}')}$progress',
        if (c.detail.isNotEmpty) c.detail,
      ].join('\n')),
      isThreeLine: c.detail.isNotEmpty,
    );
  }
}

/// A short message; a new one replaces the one showing (no queue of repeats after quick taps).
void toast(BuildContext context, String text) => ScaffoldMessenger.of(context)
  ..hideCurrentSnackBar()
  ..showSnackBar(SnackBar(content: Text(text)));

/// Asks for the server's new address (for example a test PC that got a new IP) and moves there.
Future<void> changeAddress(BuildContext context, Session session) async {
  final l = L.of(context);
  final current = Uri.tryParse(session.pairing?.baseUrl ?? '');
  final ctl = TextEditingController(
      text: current == null ? '' : '${current.scheme}://${current.host}${current.hasPort ? ':${current.port}' : ''}');
  String? error;
  var busy = false;
  final moved = await showDialog<bool>(
    context: context,
    builder: (ctx) => StatefulBuilder(
      builder: (ctx, setInner) => AlertDialog(
        title: Text(l.t('server_address')),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          Text(l.t('server_address_help')),
          TextField(
              controller: ctl,
              keyboardType: TextInputType.url,
              autocorrect: false,
              decoration: InputDecoration(hintText: 'http://192.168.1.20:8000', errorText: error)),
          if (busy) const Padding(padding: EdgeInsets.only(top: 12), child: LinearProgressIndicator()),
        ]),
        actions: [
          TextButton(onPressed: busy ? null : () => Navigator.pop(ctx, false), child: Text(l.t('cancel'))),
          FilledButton(
              onPressed: busy
                  ? null
                  : () async {
                      setInner(() {
                        busy = true;
                        error = null;
                      });
                      final err = await session.moveTo(ctl.text);
                      if (!ctx.mounted) return;
                      if (err == null) {
                        Navigator.pop(ctx, true);
                      } else {
                        setInner(() {
                          busy = false;
                          error = err;
                        });
                      }
                    },
              child: Text(l.t('check_save'))),
        ],
      ),
    ),
  );
  if (moved == true && context.mounted) toast(context, l.t('address_changed'));
}
