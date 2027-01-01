// BOQ on the phone: catalog from the visit list, live totals, only changed lines are sent.
import 'package:creditnexa_field/src/boq.dart';
import 'package:creditnexa_field/src/models.dart';
import 'package:creditnexa_field/src/screens/boq_screen.dart';
import 'package:creditnexa_field/src/screens/item_screen.dart';
import 'package:creditnexa_field/src/session.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'rules_test.dart' show listJson;

const catalog = [
  {'key': 'sub_sub_work:6', 'label': 'Structure → Columns → RC column C25', 'unit_price': '9200.00', 'unit_measure': 'm³'},
  {'key': 'sub_sub_work:7', 'label': 'Structure → Slabs → RC slab C25', 'unit_price': '8800.00', 'unit_measure': 'm³'},
  {'key': 'sub_work:3', 'label': 'Finishing → Painting', 'unit_price': '150.00', 'unit_measure': ''},
];

Session sessionWith({int? city, Map<String, String> lines = const {}, bool geo = false}) {
  final json = listJson();
  final house = ((json['visits'] as List).first['items'] as List).first as Map<String, dynamic>;
  house['boq'] = {'city_id': city, 'city_name': city == null ? '' : 'Mekelle Hawelti', 'lines': lines, 'total': '0'};
  json['boq_catalog'] = {'4': catalog};
  json['boq_geo'] = geo
      ? {
          'regions': [{'id': 1, 'name': 'Tigray'}, {'id': 9, 'name': 'Amhara'}],
          'zones': [{'id': 2, 'name': 'Mekelle', 'region_id': 1}, {'id': 8, 'name': 'Gondar', 'region_id': 9}],
          'cities': [{'id': 4, 'name': 'Hawelti', 'zone_id': 2}, {'id': 7, 'name': 'Azezo', 'zone_id': 8}],
        }
      : null;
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

void main() {
  test('totals and changed lines', () {
    final rows = [for (final r in catalog) BoqRow(r)];
    expect(boqTotal(rows, {'sub_sub_work:6': '2', 'sub_work:3': '10'}), 18400 + 1500);
    expect(changedLines(rows, {'sub_sub_work:6': '2.0000'}, {'sub_sub_work:6': '2', 'sub_work:3': '10'}),
        {'sub_work:3': '10'});
    expect(changedLines(rows, {'sub_sub_work:6': '2.0000'}, {'sub_sub_work:6': ''}), {'sub_sub_work:6': '0'});
    expect(money(1234567.5), '1,234,567.50');
    expect(parseQty('abc')!.isNaN, isTrue);
  });

  testWidgets('enter quantities, see the total, save once', (tester) async {
    final s = sessionWith(city: 4, lines: {'sub_sub_work:6': '2.0000'});
    final house = s.list.visits.first.items.first;
    await tester.pumpWidget(MaterialApp(home: ItemScreen(s, house)));
    expect(find.text('BOQ'), findsWidgets); // checklist line + button
    await tester.tap(find.byKey(const Key('open-boq')));
    await tester.pumpAndSettle();
    expect(find.byType(BoqScreen), findsOneWidget);
    expect(find.text('Woreda: Mekelle Hawelti'), findsOneWidget);
    expect(find.text('ETB 18,400.00'), findsOneWidget); // 2 m³ × 9,200 already in CreditNexa

    await tester.enterText(find.byKey(const Key('qty-sub_work:3')), '10');
    await tester.pump();
    expect(find.text('ETB 19,900.00'), findsOneWidget);
    expect(find.text('2 of 3 entered'), findsOneWidget);

    await tapSave(tester);
    expect(find.byType(BoqScreen), findsNothing);
    final boq = s.captures.where((c) => c.kind == 'boq').toList();
    expect(boq.length, 1);
    expect(boq.single.fields, {'city': '', 'lines': {'sub_work:3': '10'}});

    // Reopen: the saved 10 shows; the checklist counts the BOQ.
    await tester.tap(find.byKey(const Key('open-boq')));
    await tester.pumpAndSettle();
    expect(find.text('ETB 19,900.00'), findsOneWidget);
  });

  testWidgets('a building with no woreda picks one first', (tester) async {
    final s = sessionWith(geo: true);
    final house = s.list.visits.first.items.first;
    await tester.pumpWidget(MaterialApp(home: BoqScreen(s, house)));
    expect(find.text('Pick the woreda: unit prices depend on it.'), findsOneWidget);
    expect(find.byKey(const Key('qty-sub_work:3')), findsNothing);

    for (final pick in [['Region', 'Tigray'], ['Zone', 'Mekelle'], ['Woreda', 'Hawelti']]) {
      await tester.tap(find.widgetWithText(DropdownButtonFormField<int>, pick[0]));
      await tester.pumpAndSettle();
      await tester.tap(find.text(pick[1]).last);
      await tester.pumpAndSettle();
    }
    await tester.enterText(find.byKey(const Key('qty-sub_sub_work:7')), '1.5');
    await tester.pump();
    expect(find.text('ETB 13,200.00'), findsOneWidget);
    await tapSave(tester);
    final boq = s.captures.singleWhere((c) => c.kind == 'boq');
    expect(boq.fields, {'city': '4', 'lines': {'sub_sub_work:7': '1.5'}});
  });

  testWidgets('a wrong quantity is not saved', (tester) async {
    final s = sessionWith(city: 4);
    final house = s.list.visits.first.items.first;
    await tester.pumpWidget(MaterialApp(home: BoqScreen(s, house)));
    await tester.enterText(find.byKey(const Key('qty-sub_work:3')), '1..2');
    await tester.pump();
    await tapSave(tester);
    expect(s.captures.where((c) => c.kind == 'boq'), isEmpty);
    expect(find.byType(BoqScreen), findsOneWidget);
  });

  testWidgets('changing the region clears zone and woreda', (tester) async {
    final s = sessionWith(geo: true);
    final house = s.list.visits.first.items.first;
    await tester.pumpWidget(MaterialApp(home: BoqScreen(s, house)));
    Future<void> pick(String field, String value) async {
      await tester.tap(find.widgetWithText(DropdownButtonFormField<int>, field));
      await tester.pumpAndSettle();
      await tester.tap(find.text(value).last);
      await tester.pumpAndSettle();
    }

    await pick('Region', 'Tigray');
    await pick('Zone', 'Mekelle');
    await pick('Woreda', 'Hawelti');
    expect(find.byKey(const Key('qty-sub_sub_work:6')), findsOneWidget);
    await pick('Region', 'Amhara');
    expect(find.text('Mekelle'), findsNothing);
    expect(find.text('Hawelti'), findsNothing);
    expect(find.byKey(const Key('qty-sub_sub_work:6')), findsNothing);
    expect(tester.takeException(), isNull);
  });
}
