// The details form: one tap saves once and closes; reopening shows what was saved.
import 'package:creditnexa_field/src/api.dart';
import 'package:creditnexa_field/src/models.dart';
import 'package:creditnexa_field/src/screens/details_screen.dart';
import 'package:creditnexa_field/src/screens/item_screen.dart';
import 'package:creditnexa_field/src/session.dart';
import 'package:creditnexa_field/src/store.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'rules_test.dart' show listJson;

Future<Session> session() async {
  final s = Session(MemoryStore());
  s.list = WorkList(listJson(), DateTime.now().subtract(const Duration(minutes: 1)));
  return s;
}

void main() {
  testWidgets('Save once, the screen closes, and the form reopens with the saved values', (tester) async {
    final s = await session();
    final house = s.list.visits.first.items.first;
    await tester.pumpWidget(MaterialApp(home: ItemScreen(s, house)));
    await tester.tap(find.text('Fill details'));
    await tester.pumpAndSettle();
    expect(find.byType(DetailsScreen), findsOneWidget);

    await tester.enterText(find.widgetWithText(TextField, 'Floors'), '4');
    final save = find.widgetWithText(FilledButton, 'Save');
    await tester.ensureVisible(save);
    await tester.tap(save);
    await tester.tap(save, warnIfMissed: false); // a quick second tap must not save twice
    await tester.pumpAndSettle();

    expect(find.byType(DetailsScreen), findsNothing);
    final details = s.captures.where((c) => c.kind == 'details').toList();
    expect(details.length, 1);
    expect(details.single.fields, {'floors': 4});

    // Reopen: shows 4 (saved on the phone), not the 1 from the older visit list.
    await tester.tap(find.text('Fill details'));
    await tester.pumpAndSettle();
    expect(find.widgetWithText(TextField, '4'), findsOneWidget);
    expect(find.text('Showing what you last saved.'), findsOneWidget);

    // Saving without changes sends nothing.
    final save2 = find.widgetWithText(FilledButton, 'Save');
    await tester.ensureVisible(save2);
    await tester.tap(save2);
    await tester.pumpAndSettle();
    expect(s.captures.where((c) => c.kind == 'details').length, 1);
  });

  testWidgets('A refreshed visit list reaches a screen that is already open', (tester) async {
    final s = await session();
    final house = s.list.visits.first.items.first;
    await tester.pumpWidget(MaterialApp(home: ItemScreen(s, house)));
    expect(find.text('2 / 5'), findsOneWidget);

    final json = listJson();
    ((json['visits'] as List).first['items'] as List).first['photos'] = 5;
    s.list = WorkList(json, DateTime.now());
    // ignore: invalid_use_of_protected_member, invalid_use_of_visible_for_testing_member
    s.notifyListeners();
    await tester.pump();
    expect(find.text('5 / 5'), findsOneWidget);
  });

  test('A "use this address" link waits for the officer, and only when paired', () async {
    final s = await session();
    final link = 'creditnexa-field://address?u=${Uri.encodeComponent('http://10.1.1.9:8000/field/api/v1/')}';
    s.offer(link);
    expect(s.offeredAddress, isNull); // not paired: nothing to move
    s.pairing = Pairing('http://10.10.80.76:8000/field/api/v1/', 'k');
    s.offer(link);
    expect(s.offeredAddress, 'http://10.1.1.9:8000/field/api/v1/');
    expect(s.pairing!.baseUrl, 'http://10.10.80.76:8000/field/api/v1/'); // unchanged until confirmed
    s.offeredAddress = null;
    s.offer('creditnexa-field://address?u=${Uri.encodeComponent('http://10.10.80.76:8000/')}');
    expect(s.offeredAddress, isNull); // same address as now
  });
}
