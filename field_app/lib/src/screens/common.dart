import 'package:flutter/material.dart';

import '../l10n.dart';
import '../models.dart';

const brandGreen = Color(0xFF1F6F43);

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
      _ => l.t('note'),
    };
    final progress = c.status == Status.receiving && c.photoSize > 0
        ? ' ${(100 * c.received / c.photoSize).round()}%'
        : '';
    return ListTile(
      dense: true,
      leading: Icon(statusIcon(c.status), color: statusColor(c.status)),
      title: Text(kind),
      subtitle: Text([
        '${l.t('st_${c.status}')}$progress',
        if (c.detail.isNotEmpty) c.detail,
      ].join('\n')),
      isThreeLine: c.detail.isNotEmpty,
    );
  }
}

void toast(BuildContext context, String text) =>
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
