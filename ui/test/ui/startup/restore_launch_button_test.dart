import 'dart:ui' show SemanticsAction;

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:ui/ui/startup/restore_launch_button.dart';

void main() {
  testWidgets('restore launch button exposes its purpose to assistive tech', (
    WidgetTester tester,
  ) async {
    var pressed = false;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: RestoreLaunchButton(onPressed: () => pressed = true),
        ),
      ),
    );
    await tester.pumpAndSettle();

    final node = tester.getSemantics(find.byType(RestoreLaunchButton));
    expect(node.label, 'Restore a downloaded backup');
    expect(node.getSemanticsData().hasAction(SemanticsAction.tap), isTrue);

    await tester.tap(find.byType(RestoreLaunchButton));
    expect(pressed, isTrue);
  });
}
