import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:ui/providers/recovery_reconciliation_provider.dart';
import 'package:ui/ui/layout/restore_orphan_dialog.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeOrphansNotifier extends PendingRestoreOrphansNotifier {
  String? resolveError;
  final List<({PendingRestoreOrphan orphan, bool adopt})> resolutions = [];

  @override
  Future<String?> resolveOrphan(
    PendingRestoreOrphan orphan, {
    required bool adopt,
  }) async {
    resolutions.add((orphan: orphan, adopt: adopt));
    return resolveError;
  }
}

const _orphan = PendingRestoreOrphan(
  journalId: 'journal-1',
  projectId: 'project-shop',
  serverId: 'server-1',
  projectName: 'Shop',
  database: 'orders',
  databaseName: 'dd_shop_orders',
);

Future<void> _pumpDialog(
  WidgetTester tester,
  _FakeOrphansNotifier notifier,
) async {
  await tester.pumpWidget(
    ProviderScope(
      overrides: [pendingRestoreOrphansProvider.overrideWith(() => notifier)],
      child: const MaterialApp(
        home: Scaffold(body: RestoreOrphanDialog(orphan: _orphan)),
      ),
    ),
  );
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('adopting resolves and closes the dialog', (tester) async {
    final notifier = _FakeOrphansNotifier();
    var popped = false;
    await tester.pumpWidget(
      ProviderScope(
        overrides: [pendingRestoreOrphansProvider.overrideWith(() => notifier)],
        child: MaterialApp(
          home: Builder(
            builder: (context) => Scaffold(
              body: TextButton(
                key: const Key('open-dialog'),
                onPressed: () async {
                  popped =
                      await showDialog<bool>(
                        context: context,
                        builder: (_) =>
                            const RestoreOrphanDialog(orphan: _orphan),
                      ) ??
                      false;
                },
                child: const Text('Open'),
              ),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.byKey(const Key('open-dialog')));
    await tester.pumpAndSettle();

    expect(find.text('Review interrupted restore'), findsOneWidget);
    expect(find.textContaining('dd_shop_orders'), findsWidgets);
    await tester.tap(find.byKey(const Key('restore-orphan-adopt-button')));
    await tester.pumpAndSettle();

    expect(notifier.resolutions, hasLength(1));
    expect(notifier.resolutions.single.adopt, isTrue);
    expect(notifier.resolutions.single.orphan.databaseName, 'dd_shop_orders');
    expect(popped, isTrue);
    expect(find.text('Review interrupted restore'), findsNothing);
  });

  testWidgets('dropping asks for confirmation first', (tester) async {
    final notifier = _FakeOrphansNotifier();
    await _pumpDialog(tester, notifier);

    await tester.tap(find.byKey(const Key('restore-orphan-drop-button')));
    await tester.pumpAndSettle();

    expect(
      find.byKey(const Key('restore-orphan-drop-confirm-dialog')),
      findsOneWidget,
    );
    expect(notifier.resolutions, isEmpty);

    await tester.tap(
      find.byKey(const Key('restore-orphan-drop-confirm-button')),
    );
    await tester.pumpAndSettle();

    expect(notifier.resolutions, hasLength(1));
    expect(notifier.resolutions.single.adopt, isFalse);
  });

  testWidgets('a failed choice stays open with feedback', (tester) async {
    final notifier = _FakeOrphansNotifier()
      ..resolveError = 'Could not reach the server. Try again.';
    await _pumpDialog(tester, notifier);

    await tester.tap(find.byKey(const Key('restore-orphan-adopt-button')));
    await tester.pumpAndSettle();

    expect(find.text('Could not reach the server. Try again.'), findsOneWidget);
    expect(find.text('Review interrupted restore'), findsOneWidget);
    expect(notifier.resolutions, hasLength(1));
  });

  testWidgets('later dismisses without resolving', (tester) async {
    final notifier = _FakeOrphansNotifier();
    var popped = true;
    await tester.pumpWidget(
      ProviderScope(
        overrides: [pendingRestoreOrphansProvider.overrideWith(() => notifier)],
        child: MaterialApp(
          home: Builder(
            builder: (context) => Scaffold(
              body: TextButton(
                key: const Key('open-dialog'),
                onPressed: () async {
                  popped =
                      await showDialog<bool>(
                        context: context,
                        builder: (_) =>
                            const RestoreOrphanDialog(orphan: _orphan),
                      ) ??
                      true;
                },
                child: const Text('Open'),
              ),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.byKey(const Key('open-dialog')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('restore-orphan-later-button')));
    await tester.pumpAndSettle();

    expect(notifier.resolutions, isEmpty);
    expect(popped, isFalse);
  });
}
