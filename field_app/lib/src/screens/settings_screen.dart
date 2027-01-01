import 'dart:io';

import 'package:flutter/material.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';

import '../api.dart';
import '../l10n.dart';
import '../session.dart';
import 'common.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen(this.session, {super.key});

  final Session session;

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  String _version = '';
  String? _update;

  @override
  void initState() {
    super.initState();
    PackageInfo.fromPlatform().then((i) {
      if (mounted) setState(() => _version = '${i.version} (${i.buildNumber})');
    });
  }

  Future<void> _check() async {
    final l = L.of(context);
    final api = widget.session.api;
    if (api == null) return;
    try {
      final info = await api.appLatest();
      final mine = int.tryParse((await PackageInfo.fromPlatform()).buildNumber) ?? 0;
      if (!mounted) return;
      if (info['available'] == true && (info['version_code'] as int) > mine) {
        // A 32-bit phone (Platform.version ends with "android_arm") needs the 32-bit build.
        final arm32 = Platform.version.contains('"android_arm"') && info['download_url_arm32'] != null;
        setState(() => _update = '${info[arm32 ? 'download_url_arm32' : 'download_url']}');
        toast(context, l.t('update_available', {'v': info['version_name']}));
      } else {
        toast(context, l.t('up_to_date'));
      }
    } on ApiException catch (e) {
      if (mounted) toast(context, e.message);
    }
  }

  Future<void> _wipe() async {
    final l = L.of(context);
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        content: Text(l.t('wipe_confirm', {'n': widget.session.waiting})),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: Text(l.t('cancel'))),
          FilledButton(
              style: FilledButton.styleFrom(backgroundColor: Colors.red),
              onPressed: () => Navigator.pop(ctx, true),
              child: Text(l.t('wipe'))),
        ],
      ),
    );
    if (ok != true) return;
    await widget.session.wipe();
    if (mounted) Navigator.of(context).popUntil((r) => r.isFirst);
  }

  Future<void> _language(String lang) async {
    L.current.value = lang;
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('lang', lang);
    setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final l = L.of(context);
    final me = widget.session.me;
    final expires = DateTime.tryParse('${me['expires_at'] ?? ''}');
    return Scaffold(
      appBar: AppBar(title: Text(l.t('settings'))),
      body: ListView(padding: const EdgeInsets.only(bottom: 24), children: [
        Card(
            child: Column(children: [
          ListTile(
            leading: const Icon(Icons.language),
            title: Text(l.t('language')),
            trailing: SegmentedButton<String>(
              segments: const [
                ButtonSegment(value: 'ti', label: Text('ትግ')),
                ButtonSegment(value: 'en', label: Text('EN'))
              ],
              selected: {L.current.value},
              onSelectionChanged: (s) => _language(s.first),
            ),
          ),
          ListTile(
            leading: const Icon(Icons.phone_android),
            title: Text(l.t('paired_as', {'name': me['user'] ?? ''})),
            subtitle: Text([
              if (expires != null) l.t('key_until', {'date': expires.toLocal().toString().substring(0, 10)}),
            ].join('\n')),
          ),
          ListTile(
            leading: const Icon(Icons.dns),
            title: Text(l.t('server_address')),
            subtitle: Text(widget.session.pairing?.baseUrl ?? ''),
            trailing: const Icon(Icons.edit),
            onTap: () async {
              await changeAddress(context, widget.session);
              if (mounted) setState(() {});
            },
          ),
          ListTile(
            leading: const Icon(Icons.system_update),
            title: Text(l.t('check_update')),
            subtitle: Text(_version),
            onTap: _check,
            trailing: _update == null
                ? null
                : FilledButton(
                    onPressed: () => launchUrl(Uri.parse(_update!), mode: LaunchMode.externalApplication),
                    child: Text(l.t('download'))),
          ),
        ])),
        const SizedBox(height: 8),
        Card(
          child: ListTile(
            leading: const Icon(Icons.delete_forever_outlined, color: Color(0xFFB3261E)),
            title: Text(l.t('wipe'), style: const TextStyle(color: Color(0xFFB3261E), fontWeight: FontWeight.w600)),
            onTap: _wipe,
          ),
        ),
      ]),
    );
  }
}
