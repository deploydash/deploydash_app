import 'package:flutter_test/flutter_test.dart';

import '_support/server_management_harness.dart';

/// Server Management Docker storage.
///
/// One of nine files T-3.6.2 split `server_management_view_test.dart` into,
/// one per tab, mirroring `lib/ui/server/management/`.
void main() {
  ensureSqliteRuntimeAvailable();

  testWidgets(
    'Docker storage clears the previous server figures when the server changes',
    (tester) async {
      final sshService = FirstCallOnlyDockerStorageSshService();
      final database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);

      // The tree is pumped in place with only `server` changing, so the
      // section's State is *updated* rather than remounted. Remounting would
      // run initState and start from an empty cache, which would let this
      // test pass with no didUpdateWidget at all.
      final overrides = [
        appDatabaseProvider.overrideWithValue(database),
        serverConnectionPayloadResolverProvider.overrideWithValue(
          testServerConnectionPayload,
        ),
        sshServiceProvider.overrideWithValue(sshService),
      ];

      Future<void> pumpWithServer(Server server) async {
        await tester.pumpWidget(
          ProviderScope(
            overrides: overrides,
            child: MaterialApp(
              home: Scaffold(body: ServerManagementView(server: server)),
            ),
          ),
        );
        await tester.pumpAndSettle();
      }

      Future<void> revealDockerStorage() async {
        final settingsScrollable = find
            .descendant(
              of: find.byKey(const Key('server-management-system-tab')),
              matching: find.byType(Scrollable),
            )
            .first;
        await tester.scrollUntilVisible(
          find.byKey(const Key('server-management-docker-storage-section')),
          260,
          scrollable: settingsScrollable,
        );
        await tester.pumpAndSettle();
      }

      await pumpWithServer(serverWithCredentials);
      await tester.tap(find.widgetWithText(Tab, 'Settings'));
      await tester.pumpAndSettle();
      await revealDockerStorage();

      expect(
        find.text('700 MB'),
        findsOneWidget,
        reason:
            'precondition: the first server\u2019s unused image size is on screen',
      );
      expect(
        sshService.statusCalls,
        1,
        reason: 'precondition: exactly one fetch has happened so far',
      );

      // Same tree, different server: this is an update, not a remount.
      await pumpWithServer(serverWithAlternateCredentials);
      await revealDockerStorage();

      expect(
        find.text('700 MB'),
        findsNothing,
        reason:
            'the previous machine\u2019s Docker usage must not appear '
            'under a different server\u2019s name (G-33)',
      );
      expect(
        find.text('450 MB'),
        findsNothing,
        reason: 'every cached figure clears, not just the first one',
      );
      expect(
        sshService.statusCalls,
        2,
        reason:
            'switching servers refetches rather than leaving the pane '
            'permanently blank',
      );
    },
  );

  testWidgets(
    'Docker storage shows zero unused images when every image is active',
    (tester) async {
      final sshService = DockerStorageSshService(
        storageOverride: <String, dynamic>{
          'images': <String, dynamic>{
            'size_bytes': 87960000,
            'reclaimable_bytes': 0,
            'total_count': 1,
            'active_count': 1,
          },
          'build_cache': <String, dynamic>{
            'size_bytes': 450000000,
            'reclaimable_bytes': 450000000,
            'total_count': 28,
          },
          'checked_at': '2026-05-30T12:00:00Z',
        },
      );
      final database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);
      final overrides = [
        appDatabaseProvider.overrideWithValue(database),
        serverConnectionPayloadResolverProvider.overrideWithValue(
          testServerConnectionPayload,
        ),
        sshServiceProvider.overrideWithValue(sshService),
      ];
      await tester.pumpWidget(
        ProviderScope(
          overrides: overrides,
          child: MaterialApp(
            home: Scaffold(
              body: ServerManagementView(server: serverWithCredentials),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.widgetWithText(Tab, 'Settings'));
      await tester.pumpAndSettle();

      final settingsScrollable = find
          .descendant(
            of: find.byKey(const Key('server-management-system-tab')),
            matching: find.byType(Scrollable),
          )
          .first;
      await tester.scrollUntilVisible(
        find.byKey(const Key('server-management-docker-storage-section')),
        260,
        scrollable: settingsScrollable,
      );
      await tester.pumpAndSettle();

      expect(find.text('Unused images'), findsOneWidget);
      expect(find.text('0 B'), findsOneWidget);
      expect(find.text('Unused image count'), findsOneWidget);
      expect(find.text('0'), findsOneWidget);
      expect(find.text('88.0 MB'), findsNothing);
      expect(find.text('Reclaimable now'), findsOneWidget);
    },
  );

  testWidgets('Docker storage settles after a deduplicated status request', (
    tester,
  ) async {
    final sshService = _DedupingDockerStorageSshService(dedupTimes: 2);
    await _pumpStorageSection(tester, sshService);
    await _revealDockerStorage(tester);

    expect(find.text('700 MB'), findsOneWidget);
    expect(sshService.statusCalls, 3);
    expect(find.textContaining('Duplicate operation'), findsNothing);
  });

  testWidgets('Docker storage reports when deduplication never settles', (
    tester,
  ) async {
    final sshService = _DedupingDockerStorageSshService(dedupTimes: 1000000);
    await _pumpStorageSection(tester, sshService);
    await _revealDockerStorage(tester);

    expect(
      find.text('Docker storage is busy. Try refreshing again.'),
      findsOneWidget,
    );
    expect(sshService.statusCalls, greaterThan(1));
  });
}

Future<void> _pumpStorageSection(
  WidgetTester tester,
  DockerStorageSshService sshService,
) async {
  final database = AppDatabase.forTesting(NativeDatabase.memory());
  addTearDown(database.close);
  await tester.pumpWidget(
    ProviderScope(
      overrides: [
        appDatabaseProvider.overrideWithValue(database),
        serverConnectionPayloadResolverProvider.overrideWithValue(
          testServerConnectionPayload,
        ),
        sshServiceProvider.overrideWithValue(sshService),
      ],
      child: MaterialApp(
        home: Scaffold(
          body: ServerManagementView(server: serverWithCredentials),
        ),
      ),
    ),
  );
  await tester.pumpAndSettle();
  await tester.tap(find.widgetWithText(Tab, 'Settings'));
  await tester.pumpAndSettle();
}

Future<void> _revealDockerStorage(WidgetTester tester) async {
  final settingsScrollable = find
      .descendant(
        of: find.byKey(const Key('server-management-system-tab')),
        matching: find.byType(Scrollable),
      )
      .first;
  await tester.scrollUntilVisible(
    find.byKey(const Key('server-management-docker-storage-section')),
    260,
    scrollable: settingsScrollable,
  );
  await tester.pumpAndSettle();
}

class _DedupingDockerStorageSshService extends DockerStorageSshService {
  _DedupingDockerStorageSshService({required this.dedupTimes});

  int dedupTimes;

  @override
  Future<Map<String, dynamic>> runWorkflowLegacy({
    required String workflowId,
    required String operationId,
    Map<String, dynamic>? connection,
    Map<String, dynamic>? params,
    void Function(Map<String, dynamic> event)? onEvent,
    void Function(int taskId)? onTaskStarted,
    bool serializePerHost = true,
  }) async {
    if (workflowId == 'server' &&
        operationId == 'docker_storage_status' &&
        dedupTimes > 0) {
      dedupTimes -= 1;
      statusCalls += 1;
      return const <String, dynamic>{
        'status': 'success',
        'code': 'ENGINE_OPERATION_DEDUPED',
        'msg': 'Duplicate operation request ignored (already queued/running).',
      };
    }
    return super.runWorkflowLegacy(
      workflowId: workflowId,
      operationId: operationId,
      connection: connection,
      params: params,
      onEvent: onEvent,
      onTaskStarted: onTaskStarted,
      serializePerHost: serializePerHost,
    );
  }
}
