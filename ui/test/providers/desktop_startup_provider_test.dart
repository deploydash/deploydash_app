import 'dart:io';

import 'package:drift/native.dart';
import 'package:ui/data/local/app_data_directory.dart';
import 'package:ui/data/local/app_database.dart';
import 'package:ui/data/local/app_preferences_repository.dart';
import 'package:ui/data/local/app_release_repository.dart';
import 'package:ui/data/local/project_repository.dart';
import 'package:ui/data/local/server_credential_repository.dart';
import 'package:ui/providers/desktop_startup_provider.dart';
import 'package:ui/providers/recovery_reconciliation_provider.dart';
import 'package:ui/providers/server_provider.dart';
import 'package:ui/providers/shell_terminal_provider.dart';
import 'package:ui/services/app_analytics_service.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import '../_support/fake_analytics_service.dart';
import '../_support/legacy_ssh_service.dart';
import '../_support/sqlite_test_harness.dart';

void main() {
  test(
    'startup actions run update checking and runtime warmup outside a widget',
    () async {
      var updateChecks = 0;
      var runtimeWarmups = 0;
      final container = ProviderContainer(
        overrides: [
          desktopUpdateCheckerProvider.overrideWithValue(() async {
            updateChecks += 1;
          }),
          desktopRuntimeWarmupProvider.overrideWithValue(() async {
            runtimeWarmups += 1;
          }),
        ],
      );
      addTearDown(container.dispose);

      final actions = container.read(desktopStartupActionsProvider);
      await actions.checkForDesktopUpdates();
      await actions.preloadPythonRuntime();

      expect(updateChecks, 1);
      expect(runtimeWarmups, 1);
    },
  );

  test(
    'startup runtime warmup suppresses local runtime loading failures',
    () async {
      final container = ProviderContainer(
        overrides: [
          desktopRuntimeWarmupProvider.overrideWithValue(
            () async => throw FileSystemException('data directory unavailable'),
          ),
        ],
      );
      addTearDown(container.dispose);

      await container
          .read(desktopStartupActionsProvider)
          .preloadPythonRuntime();
    },
  );

  test('startup actions hydrate analytics context through the seam', () async {
    var hydrations = 0;
    final container = ProviderContainer(
      overrides: [
        analyticsContextHydratorProvider.overrideWithValue(() async {
          hydrations += 1;
        }),
      ],
    );
    addTearDown(container.dispose);

    await container
        .read(desktopStartupActionsProvider)
        .hydrateAnalyticsContext();

    expect(hydrations, 1);
  });

  group('syncTelemetryEnabled', () {
    final sqliteAvailable = ensureSqliteRuntimeAvailable();

    Future<ProviderContainer> consentContainer({
      required AppPreferencesRepository repository,
      required FakeAnalyticsService analytics,
      required void Function() onHydrate,
    }) async {
      final appDataDir = Directory.systemTemp.createTempSync(
        'deploydash-telemetry-sync-test-',
      );
      debugOverrideAppDataDirectoryResolver(() async => appDataDir);
      debugOverrideAppAnalyticsService(analytics);
      final container = ProviderContainer(
        overrides: [
          appPreferencesRepositoryProvider.overrideWithValue(repository),
          appAnalyticsServiceProvider.overrideWithValue(analytics),
          analyticsContextHydratorProvider.overrideWithValue(() async {
            onHydrate();
          }),
        ],
      );
      addTearDown(() async {
        container.dispose();
        debugOverrideAppAnalyticsService(null);
        debugResetAppDataDirectoryTestState();
        if (await appDataDir.exists()) {
          await appDataDir.delete(recursive: true);
        }
      });
      return container;
    }

    test('syncs the stored switch and reports once when unasked', () async {
      final database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);
      final repository = AppPreferencesRepository(database);
      final analytics = FakeAnalyticsService();
      var hydrations = 0;
      final container = await consentContainer(
        repository: repository,
        analytics: analytics,
        onHydrate: () => hydrations += 1,
      );

      await container
          .read(desktopStartupActionsProvider)
          .syncTelemetryEnabled();
      await container
          .read(desktopStartupActionsProvider)
          .syncTelemetryEnabled();

      // Unasked reads as on: one init, one applied switch, one app_started,
      // one hydration -- and the second call is a no-op.
      expect(analytics.initializeCallCount, 1);
      expect(analytics.setTelemetryCallCount, 1);
      expect(analytics.lastSetTelemetryEnabled, isTrue);
      expect(analytics.appStartedCallCount, 1);
      expect(hydrations, 1);
    }, skip: !sqliteAvailable);

    test('reports a previous crash as part of the on sync', () async {
      final database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);
      final repository = AppPreferencesRepository(database);
      await repository.setTelemetryEnabled(enabled: true);
      final analytics = FakeAnalyticsService();
      final container = await consentContainer(
        repository: repository,
        analytics: analytics,
        onHydrate: () {},
      );
      final crashStore = FileCrashMarkerStore(await resolveAppDataDirectory());
      crashStore.write(
        buildCrashMarkerPayload(
          errorType: 'StateError',
          timestamp: DateTime.utc(2026, 9, 10),
        ),
      );

      await container
          .read(desktopStartupActionsProvider)
          .syncTelemetryEnabled();

      expect(analytics.previousSessionCrashes, ['StateError']);
      expect(crashStore.markerFile.existsSync(), isFalse);
    }, skip: !sqliteAvailable);

    test('applies opt-out without reporting or hydrating', () async {
      final database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);
      final repository = AppPreferencesRepository(database);
      await repository.setTelemetryEnabled(enabled: false);
      final analytics = FakeAnalyticsService();
      var hydrations = 0;
      final container = await consentContainer(
        repository: repository,
        analytics: analytics,
        onHydrate: () => hydrations += 1,
      );
      final crashStore = FileCrashMarkerStore(await resolveAppDataDirectory());
      crashStore.write(
        buildCrashMarkerPayload(
          errorType: 'StateError',
          timestamp: DateTime.utc(2026, 9, 10),
        ),
      );

      await container
          .read(desktopStartupActionsProvider)
          .syncTelemetryEnabled();

      expect(analytics.initializeCallCount, 0);
      expect(analytics.setTelemetryCallCount, 1);
      expect(analytics.lastSetTelemetryEnabled, isFalse);
      expect(analytics.appStartedCallCount, 0);
      expect(analytics.previousSessionCrashes, isEmpty);
      expect(hydrations, 0);
      expect(crashStore.markerFile.existsSync(), isTrue);
    }, skip: !sqliteAvailable);

    test('never reports twice when already initialized', () async {
      final database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);
      final repository = AppPreferencesRepository(database);
      final analytics = FakeAnalyticsService();
      // As-shipped `main` already initialized and reported pre-unlock.
      await analytics.initialize();
      analytics.trackAppStarted();
      var hydrations = 0;
      final container = await consentContainer(
        repository: repository,
        analytics: analytics,
        onHydrate: () => hydrations += 1,
      );

      await container
          .read(desktopStartupActionsProvider)
          .syncTelemetryEnabled();

      expect(analytics.initializeCallCount, 1);
      expect(analytics.setTelemetryCallCount, 1);
      expect(analytics.lastSetTelemetryEnabled, isTrue);
      expect(analytics.appStartedCallCount, 1);
      expect(hydrations, 1);
    }, skip: !sqliteAvailable);
  });

  group('reconcileInterruptedOperations', () {
    final sqliteAvailable = ensureSqliteRuntimeAvailable();

    late AppDatabase database;
    late _ScriptedReconcileSshService sshService;
    late _RecordingTerminalController terminal;
    late ProviderContainer container;
    late String projectId;
    late String serverId;

    setUp(() async {
      database = AppDatabase.forTesting(NativeDatabase.memory());
      addTearDown(database.close);
      sshService = _ScriptedReconcileSshService();
      container = ProviderContainer(
        overrides: [
          appDatabaseProvider.overrideWithValue(database),
          sshServiceProvider.overrideWithValue(sshService),
          shellTerminalControllerProvider.overrideWith((ref) {
            terminal = _RecordingTerminalController(ref);
            ref.onDispose(terminal.dispose);
            return terminal;
          }),
          serverConnectionPayloadResolverProvider.overrideWithValue(
            (server) async => <String, dynamic>{
              'host': server.host,
              'username': server.sshUser,
            },
          ),
        ],
      );
      addTearDown(container.dispose);
      final server =
          await ServerRepository(
            database,
            ServerCredentialRepository(database),
          ).createServer(
            draft: const ServerDraft(
              name: 'Prod-01',
              host: '203.0.113.10',
              port: 22,
              sshUser: 'ubuntu',
              authMethod: ServerAuthMethod.sshKey,
            ),
            specs: const ServerSpecs(),
          );
      serverId = server.id;
      final project = Project(
        id: 'project-shop',
        serverId: serverId,
        name: 'Shop',
        type: 'app',
        gitUrl: 'git@github.com:acme/shop.git',
        primaryDomain: 'shop.example.com',
      );
      await ProjectRepository(database).createProject(project);
      projectId = project.id;
    });

    Future<void> seedPending({
      required String surface,
      required String operationType,
      Map<String, dynamic>? request,
    }) async {
      await AppReleaseRepository(database).createJournalEntry(
        projectId: projectId,
        serverId: serverId,
        surface: surface,
        operationType: operationType,
        request: request,
      );
    }

    test('reconciles an interrupted deploy and records the outcome', () async {
      sshService.reconcileResponse = const <String, dynamic>{
        'status': 'success',
        'operation_id': 'reconcile',
        'disposition': 'recovered_pre_cutover',
        'candidates': ['20260531t130000z-11223344'],
      };
      await seedPending(surface: 'app', operationType: 'run');

      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();

      expect(sshService.reconcileCalls, 1);
      expect(sshService.lastReconcileSettings?['project_slug'], 'shop');
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        isEmpty,
      );
      final failed = await AppReleaseRepository(database).listFailedJournal();
      expect(failed, hasLength(1));
      expect(failed.single.errorMessage, contains('recovered_pre_cutover'));
      // A second launch finds nothing pending: the pass is idempotent.
      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();
      expect(sshService.reconcileCalls, 1);
    }, skip: !sqliteAvailable);

    test('stages an orphaned restore target for review', () async {
      sshService.restoreReconcileResponse = const <String, dynamic>{
        'status': 'success',
        'operation_id': 'restore_reconcile',
        'verdict': 'orphaned',
        'database': 'orders',
        'database_name': 'dd_shop_orders',
      };
      await seedPending(
        surface: 'backup',
        operationType: 'restore_run_now',
        request: const <String, dynamic>{
          'target_database_name': 'dd_shop_orders',
        },
      );

      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();

      expect(sshService.restoreReconcileCalls, 1);
      final orphans = container.read(pendingRestoreOrphansProvider);
      expect(orphans, hasLength(1));
      expect(orphans.single.database, 'orders');
      expect(orphans.single.projectId, projectId);
      // The entry stays pending until the orphan resolves, so deferring
      // the decision re-stages it on the next launch.
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        hasLength(1),
      );
    }, skip: !sqliteAvailable);

    test('a clean restore inspect stages nothing', () async {
      sshService.restoreReconcileResponse = const <String, dynamic>{
        'status': 'success',
        'operation_id': 'restore_reconcile',
        'verdict': 'no_residue',
        'database': 'orders',
        'database_name': 'dd_shop_orders',
      };
      await seedPending(
        surface: 'backup',
        operationType: 'restore_run_now',
        request: const <String, dynamic>{
          'target_database_name': 'dd_shop_orders',
        },
      );

      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();

      expect(container.read(pendingRestoreOrphansProvider), isEmpty);
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        isEmpty,
      );
    }, skip: !sqliteAvailable);

    test('an unreachable server keeps its entries pending', () async {
      sshService.reconcileResponse = const <String, dynamic>{
        'status': 'error',
        'code': 'ENGINE_CONNECTION_ERROR',
        'msg': 'Could not establish SSH connection.',
      };
      await seedPending(surface: 'app', operationType: 'run');

      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();

      expect(sshService.reconcileCalls, 1);
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        hasLength(1),
      );
    }, skip: !sqliteAvailable);

    test('unrelated pending operations are left alone', () async {
      await seedPending(surface: 'app', operationType: 'exec');

      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();

      expect(sshService.reconcileCalls, 0);
      expect(sshService.restoreReconcileCalls, 0);
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        hasLength(1),
      );
    }, skip: !sqliteAvailable);

    test('a throwing entry cannot break the recovery pass', () async {
      // Errors are not Exceptions: a corrupt journal row must skip its
      // entry, not crash startup (PR #123 review).
      sshService.throwOnReconcile = ArgumentError('corrupt row');
      await seedPending(surface: 'app', operationType: 'run');

      await container
          .read(desktopStartupActionsProvider)
          .reconcileInterruptedOperations();

      expect(sshService.reconcileCalls, 1);
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        hasLength(1),
      );
    }, skip: !sqliteAvailable);

    test('adopting an orphan registers and clears it', () async {
      sshService.restoreReconcileResponse = const <String, dynamic>{
        'status': 'success',
        'operation_id': 'restore_reconcile',
        'verdict': 'adopted',
      };
      await seedPending(
        surface: 'backup',
        operationType: 'restore_run_now',
        request: const <String, dynamic>{
          'target_database_name': 'dd_shop_orders',
        },
      );
      final entry = (await AppReleaseRepository(
        database,
      ).listPendingJournal()).single;
      final orphan = PendingRestoreOrphan(
        journalId: entry.id,
        projectId: projectId,
        serverId: serverId,
        projectName: 'Shop',
        database: 'orders',
        databaseName: 'dd_shop_orders',
      );
      container
          .read(pendingRestoreOrphansProvider.notifier)
          .stageOrphan(orphan);

      final error = await container
          .read(pendingRestoreOrphansProvider.notifier)
          .resolveOrphan(orphan, adopt: true);

      expect(error, isNull);
      expect(sshService.restoreReconcileCalls, 1);
      expect(container.read(pendingRestoreOrphansProvider), isEmpty);
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        isEmpty,
      );
      final failed = await AppReleaseRepository(database).listFailedJournal();
      expect(failed.single.errorMessage, contains('adopted'));
    }, skip: !sqliteAvailable);

    test('a failed drop keeps the orphan staged', () async {
      sshService.restoreReconcileResponse = const <String, dynamic>{
        'status': 'error',
        'code': 'ENGINE_RUNTIME_ERROR',
        'msg': 'Could not drop the orphaned database.',
      };
      await seedPending(
        surface: 'backup',
        operationType: 'restore_run_now',
        request: const <String, dynamic>{
          'target_database_name': 'dd_shop_orders',
        },
      );
      final entry = (await AppReleaseRepository(
        database,
      ).listPendingJournal()).single;
      final orphan = PendingRestoreOrphan(
        journalId: entry.id,
        projectId: projectId,
        serverId: serverId,
        projectName: 'Shop',
        database: 'orders',
        databaseName: 'dd_shop_orders',
      );
      container
          .read(pendingRestoreOrphansProvider.notifier)
          .stageOrphan(orphan);

      final error = await container
          .read(pendingRestoreOrphansProvider.notifier)
          .resolveOrphan(orphan, adopt: false);

      expect(error, contains('Could not drop'));
      expect(container.read(pendingRestoreOrphansProvider), hasLength(1));
      expect(
        await AppReleaseRepository(database).listPendingJournal(),
        hasLength(1),
      );
    }, skip: !sqliteAvailable);
  });
}

class _RecordingTerminalController extends ShellTerminalController {
  _RecordingTerminalController(super.ref);

  final List<String> lines = [];

  @override
  void writeLine(
    String line, {
    String source = 'terminal',
    String? taskType,
    bool detail = false,
  }) {
    lines.add(line);
  }
}

class _ScriptedReconcileSshService extends LegacySshService {
  Map<String, dynamic> reconcileResponse = const <String, dynamic>{
    'status': 'success',
  };
  Map<String, dynamic> restoreReconcileResponse = const <String, dynamic>{
    'status': 'success',
  };
  int reconcileCalls = 0;
  int restoreReconcileCalls = 0;
  Map<String, dynamic>? lastReconcileSettings;
  Object? throwOnReconcile;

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
    if (workflowId == 'app' && operationId == 'reconcile') {
      reconcileCalls += 1;
      final settings = params?['settings'];
      lastReconcileSettings = settings is Map
          ? settings.map((key, value) => MapEntry(key.toString(), value))
          : null;
      final failure = throwOnReconcile;
      if (failure != null) {
        throw failure;
      }
      return reconcileResponse;
    }
    if (workflowId == 'postgres' && operationId == 'restore_reconcile') {
      restoreReconcileCalls += 1;
      return restoreReconcileResponse;
    }
    return const <String, dynamic>{'status': 'success'};
  }
}
