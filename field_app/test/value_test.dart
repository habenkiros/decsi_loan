// Land and vehicle values on the phone: suggested price, reason when far from it, live coverage.
import 'package:creditnexa_field/src/models.dart';
import 'package:creditnexa_field/src/progress.dart';
import 'package:creditnexa_field/src/screens/item_screen.dart';
import 'package:creditnexa_field/src/screens/value_screen.dart';
import 'package:creditnexa_field/src/screens/visits_screen.dart';
import 'package:creditnexa_field/src/session.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:creditnexa_field/src/value.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'rules_test.dart' show listJson;

/// Loan LR-7 asks 200,000; a truck (no value yet) and a plot (200 m², no price yet).
Map<String, dynamic> valueList({String truck = '', String suggested = '1000.00', String confidence = 'good'}) {
  final json = listJson();
  final visit = (json['visits'] as List).first as Map<String, dynamic>;
  final items = visit['items'] as List;
  (items[1] as Map<String, dynamic>)['value'] = {'estimated': truck};
  items.add({
    'kind': 'land',
    'id': 3,
    'label': 'Land',
    'site_gps': null,
    'values': {'land_size_sqm': '200.0000'},
    'photos': 0,
    'min_photos': 2,
    'photo_types_present': [],
    'required_photo_types': [],
    'value': {
      'size_sqm': '200.0000',
      'price_per_sqm': '',
      'total': '0.00',
      'tolerance_pct': 15,
      'suggested': {'value': suggested, 'confidence': confidence, 'count': 6, 'note': ''},
    },
  });
  visit['coverage'] = {
    'amount': '200000.00',
    'total': truck.isEmpty ? '0.00' : truck,
    'pct': '0.0',
    'min_pct': '125.0',
    'buildings': '0.00',
    'land': '0.00',
    'other': truck.isEmpty ? '0.00' : truck,
    'livestock': null,
  };
  return json;
}

Session sessionWith(Map<String, dynamic> json) {
  final s = Session(MemoryStore());
  s.list = WorkList(json, DateTime.now().subtract(const Duration(minutes: 1)));
  return s;
}

Future<void> tapSave(WidgetTester tester) async {
  final save = find.widgetWithText(FilledButton, 'Save');
  await tester.tap(save);
  await tester.tap(save, warnIfMissed: false); // a second quick tap must not save twice
  await tester.pumpAndSettle();
}

/// Opens the screen on top of a page, as the app does, so Save can close it.
Future<void> openOver(WidgetTester tester, Widget screen) async {
  await tester.pumpWidget(const MaterialApp(home: Scaffold()));
  tester.state<NavigatorState>(find.byType(Navigator)).push(MaterialPageRoute(builder: (_) => screen));
  await tester.pumpAndSettle();
}

/// Let a "fix this" message go away before tapping Save again.
Future<void> waitToast(WidgetTester tester) async {
  await tester.pump(const Duration(seconds: 5));
  await tester.pumpAndSettle();
}

void main() {
  test('value, reason rule, changed fields', () {
    expect(valueOf('land', {'land_size_sqm': '200', 'unit_price_per_sqm': '900'}), 180000);
    expect(valueOf('land', {'land_size_sqm': '200', 'unit_price_per_sqm': ''}), isNull);
    expect(valueOf('other', {'estimated_value': '0'}), isNull);
    expect(needsReason(1000, 1150, 15), isFalse);
    expect(needsReason(1000, 1200, 15), isTrue);
    expect(needsReason(null, 5000, 15), isFalse); // no suggestion: nothing to differ from
    expect(
        changedValues({'land_size_sqm': '200.0000', 'unit_price_per_sqm': ''},
            {'land_size_sqm': '200', 'unit_price_per_sqm': '1,000'}),
        {'unit_price_per_sqm': '1000'});
  });

  test('coverage counts values on the phone before they reach CreditNexa', () {
    final list = WorkList(valueList(), DateTime(2026, 12, 31));
    final visit = list.visits.first;
    expect(coverageOf(visit, [], list.fetchedAt)!.total, 0);
    final caps = [
      Capture(
          clientUid: 'a',
          loanId: 7,
          subjectKind: 'land',
          subjectId: 3,
          kind: 'value',
          fields: {'unit_price_per_sqm': '900'},
          capturedAt: DateTime(2027)),
      Capture(
          clientUid: 'b',
          loanId: 7,
          subjectKind: 'other',
          subjectId: 9,
          kind: 'value',
          fields: {'estimated_value': '150000'},
          capturedAt: DateTime(2027)),
    ];
    final cov = coverageOf(visit, caps, list.fetchedAt)!;
    expect((cov.total, cov.pct, cov.enough, cov.onPhone), (330000.0, 165.0, true, true));
    // A refused value does not count.
    caps.first.status = Status.refused;
    expect(coverageOf(visit, caps, list.fetchedAt)!.total, 150000);
    // The value step is done once a value is on its way.
    final truck = visit.items[1];
    expect(progressFor(truck, [], list.fetchedAt).checks.last.key, 'value');
    expect(progressFor(truck, [], list.fetchedAt).checks.last.ok, isFalse);
    expect(progressFor(truck, caps, list.fetchedAt).checks.last.ok, isTrue);
  });

  test('an older server without values shows no value step', () {
    final list = WorkList(listJson(), DateTime(2026, 12, 31));
    final truck = list.visits.first.items[1];
    expect(progressFor(truck, [], list.fetchedAt).checks.map((c) => c.key), isNot(contains('value')));
  });

  testWidgets('land: use the suggested price, see the total and coverage, save once', (tester) async {
    final s = sessionWith(valueList());
    final land = s.list.visits.first.items.last;
    await tester.pumpWidget(MaterialApp(home: ItemScreen(s, land)));
    await tester.tap(find.byKey(const Key('open-value')));
    await tester.pumpAndSettle();
    expect(find.byType(ValueScreen), findsOneWidget);
    expect(find.text('ETB 1,000.00 / m²'), findsOneWidget);
    expect(find.text('—'), findsOneWidget); // no price yet, no total

    await tester.tap(find.byKey(const Key('use-suggested')));
    await tester.pump();
    expect(find.text('ETB 200,000.00'), findsOneWidget); // 200 m² × 1,000
    expect(find.text('Covered 100%'), findsOneWidget);
    expect(find.text('min 125%'), findsOneWidget);
    expect(find.byKey(const Key('value-reason')), findsNothing);

    await tapSave(tester);
    expect(find.byType(ValueScreen), findsNothing);
    final sent = s.captures.where((c) => c.kind == 'value').toList();
    expect(sent.length, 1);
    expect(sent.single.fields, {'unit_price_per_sqm': '1000'}); // the size is the same as CreditNexa's
    expect(find.text('ETB 200,000.00'), findsOneWidget); // on the Value tile
  });

  testWidgets('land: a price far from the suggestion needs a reason', (tester) async {
    final s = sessionWith(valueList());
    final land = s.list.visits.first.items.last;
    await openOver(tester, ValueScreen(s, land));
    await tester.enterText(find.byKey(const Key('value-unit_price_per_sqm')), '2000');
    await tester.pump();
    expect(find.byKey(const Key('value-reason')), findsOneWidget);
    await tapSave(tester);
    expect(s.captures, isEmpty); // refused on the phone: no reason
    await waitToast(tester);
    await tester.enterText(find.byKey(const Key('value-reason')), 'Plot on the main road');
    await tapSave(tester);
    expect(s.captures.single.fields, {'unit_price_per_sqm': '2000', 'reason': 'Plot on the main road'});
  });

  testWidgets('vehicle: estimate, coverage on the loan card', (tester) async {
    final s = sessionWith(valueList());
    final truck = s.list.visits.first.items[1];
    await openOver(tester, ValueScreen(s, truck));
    await tester.enterText(find.byKey(const Key('value-estimated_value')), 'abc');
    await tester.pump();
    await tapSave(tester);
    expect(s.captures, isEmpty);
    await waitToast(tester);
    await tester.enterText(find.byKey(const Key('value-estimated_value')), '260000');
    await tester.pump();
    expect(find.text('Covered 130%'), findsOneWidget);
    await tapSave(tester);
    expect(s.captures.single.fields, {'estimated_value': '260000'});

    await tester.pumpWidget(MaterialApp(key: UniqueKey(), home: VisitsScreen(s)));
    await tester.pump();
    expect(find.byKey(const Key('loan-coverage')), findsOneWidget);
    expect(find.text('Covered 130%'), findsOneWidget);
  });
}
