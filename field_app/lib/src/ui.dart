// Small building blocks shared by the screens.
import 'package:flutter/material.dart';

import 'theme.dart';

/// Circular progress with the count inside ("3/5").
class Ring extends StatelessWidget {
  const Ring({required this.done, required this.total, this.size = 44, super.key});

  final int done;
  final int total;
  final double size;

  @override
  Widget build(BuildContext context) {
    final complete = total > 0 && done >= total;
    return SizedBox(
      width: size,
      height: size,
      child: Stack(alignment: Alignment.center, children: [
        SizedBox(
          width: size,
          height: size,
          child: CircularProgressIndicator(
            value: total == 0 ? 0 : done / total,
            strokeWidth: 4,
            backgroundColor: const Color(0xFFE3EAE5),
            color: complete ? brandGreen : brandGold,
            strokeCap: StrokeCap.round,
          ),
        ),
        complete
            ? Icon(Icons.check_rounded, color: brandGreen, size: size * 0.5)
            : Text('$done/$total', style: TextStyle(fontSize: size * 0.26, fontWeight: FontWeight.w700, color: ink)),
      ]),
    );
  }
}

/// A small rounded label: "GPS ✓", "Photos 2/5", "2 waiting".
class Pill extends StatelessWidget {
  const Pill(this.text, {this.icon, this.color = inkSoft, this.background = const Color(0xFFF0F3F1), super.key});

  factory Pill.ok(String text, {IconData? icon}) =>
      Pill(text, icon: icon ?? Icons.check_rounded, color: brandGreen, background: brandGreenSoft);
  factory Pill.todo(String text, {IconData? icon}) => Pill(text, icon: icon, color: inkSoft);
  factory Pill.warn(String text, {IconData? icon}) =>
      Pill(text, icon: icon, color: const Color(0xFF8A5A00), background: warnSoft);
  factory Pill.bad(String text, {IconData? icon}) =>
      Pill(text, icon: icon, color: const Color(0xFFB3261E), background: dangerSoft);

  final String text;
  final IconData? icon;
  final Color color;
  final Color background;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
        decoration: BoxDecoration(color: background, borderRadius: BorderRadius.circular(20)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) ...[Icon(icon, size: 14, color: color), const SizedBox(width: 4)],
          Text(text, style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600, color: color)),
        ]),
      );
}

enum Tone { info, warn, bad, busy }

/// A notice at the top of a screen (offline, searching, an offer), with optional buttons.
class Notice extends StatelessWidget {
  const Notice({required this.text, this.tone = Tone.info, this.icon, this.actions = const [], super.key});

  final String text;
  final Tone tone;
  final IconData? icon;
  final List<Widget> actions;

  @override
  Widget build(BuildContext context) {
    final (bg, fg) = switch (tone) {
      Tone.warn => (warnSoft, const Color(0xFF7A4F00)),
      Tone.bad => (dangerSoft, const Color(0xFF9C1F17)),
      _ => (brandGreenSoft, brandGreenDark),
    };
    return Container(
      margin: const EdgeInsets.fromLTRB(16, 6, 16, 6),
      padding: const EdgeInsets.fromLTRB(14, 12, 10, 8),
      decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(16)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          tone == Tone.busy
              ? const Padding(
                  padding: EdgeInsets.only(top: 2),
                  child: SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2)))
              : Icon(icon ?? Icons.info_outline, color: fg, size: 22),
          const SizedBox(width: 12),
          Expanded(
              child: Padding(
                  padding: const EdgeInsets.only(top: 1, bottom: 4),
                  child: Text(text, style: TextStyle(color: fg, height: 1.3)))),
        ]),
        if (actions.isNotEmpty) Align(alignment: Alignment.centerRight, child: Wrap(spacing: 4, children: actions)),
      ]),
    );
  }
}

class EmptyState extends StatelessWidget {
  const EmptyState({required this.icon, required this.text, super.key});

  final IconData icon;
  final String text;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(32, 48, 32, 32),
        child: Column(children: [
          Container(
            width: 84,
            height: 84,
            decoration: const BoxDecoration(color: brandGreenSoft, shape: BoxShape.circle),
            child: Icon(icon, size: 40, color: brandGreen),
          ),
          const SizedBox(height: 16),
          Text(text, textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodyLarge?.copyWith(color: inkSoft)),
        ]),
      );
}

class SectionTitle extends StatelessWidget {
  const SectionTitle(this.text, {this.trailing, super.key});

  final String text;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(20, 18, 16, 6),
        child: Row(children: [
          Expanded(
            child: Text(text.toUpperCase(),
                style: Theme.of(context)
                    .textTheme
                    .labelMedium
                    ?.copyWith(color: inkSoft, letterSpacing: 0.8, fontWeight: FontWeight.w700)),
          ),
          if (trailing != null) trailing!,
        ]),
      );
}

/// A big tappable task on the collateral item screen: icon, action, and where it stands.
class ActionTile extends StatelessWidget {
  const ActionTile({
    required this.icon,
    required this.title,
    required this.status,
    required this.onTap,
    this.done = false,
    this.busy = false,
    super.key,
  });

  final IconData icon;
  final String title;
  final String status;
  final VoidCallback? onTap;
  final bool done;
  final bool busy;

  @override
  Widget build(BuildContext context) => Card(
        margin: EdgeInsets.zero,
        child: InkWell(
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [
                Container(
                  width: 42,
                  height: 42,
                  decoration: BoxDecoration(
                      color: done ? brandGreenSoft : const Color(0xFFF0F3F1), borderRadius: BorderRadius.circular(12)),
                  child: busy
                      ? const Padding(padding: EdgeInsets.all(11), child: CircularProgressIndicator(strokeWidth: 2))
                      : Icon(icon, color: done ? brandGreen : ink),
                ),
                const Spacer(),
                Icon(done ? Icons.check_circle : Icons.radio_button_unchecked,
                    color: done ? brandGreen : const Color(0xFFC3CEC7), size: 22),
              ]),
              const SizedBox(height: 12),
              Text(title, maxLines: 2, style: Theme.of(context).textTheme.titleSmall?.copyWith(fontWeight: FontWeight.w700)),
              const SizedBox(height: 2),
              Text(status.isEmpty ? '—' : status,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(color: done ? brandGreen : inkSoft)),
            ]),
          ),
        ),
      );
}
