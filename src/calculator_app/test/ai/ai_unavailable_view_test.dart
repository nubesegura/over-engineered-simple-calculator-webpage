import 'package:calculator_app/ai/ai_constants.dart';
import 'package:calculator_app/ai/ai_unavailable_view.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

Future<void> _pump(
  WidgetTester tester, {
  required Size size,
  double textScale = 1.0,
}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(
    MaterialApp(
      home: MediaQuery(
        data: MediaQueryData(
          size: size,
          textScaler: TextScaler.linear(textScale),
        ),
        child: const Scaffold(body: AiUnavailableView()),
      ),
    ),
  );
}

void main() {
  const sizes = {
    'phone': Size(360, 640),
    'web': Size(1280, 800),
    'short phone at text scale 2.0': Size(360, 280),
  };

  for (final entry in sizes.entries) {
    testWidgets('shows the message without overflow on ${entry.key}',
        (tester) async {
      await _pump(
        tester,
        size: entry.value,
        textScale: entry.key.contains('2.0') ? 2.0 : 1.0,
      );

      expect(find.text(AiConstants.notAvailableMessage), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('keeps the icon out of the semantics tree', (tester) async {
    await _pump(tester, size: const Size(360, 640));

    expect(find.byIcon(Icons.info_outline), findsOneWidget);
    expect(
        find.bySemanticsLabel(AiConstants.notAvailableMessage), findsOneWidget);
  });
}
