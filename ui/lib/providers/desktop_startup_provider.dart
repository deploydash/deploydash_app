import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/local/app_data_directory.dart';
import '../data/local/app_preferences_repository.dart';
import '../data/local/app_release_repository.dart';
import '../data/local/project_repository.dart';
import '../models/result.dart';
import '../services/app_analytics_service.dart';
import '../services/project_database_settings.dart';
import '../utils/payload_codecs.dart';
import '../utils/project_slug.dart';
import '../utils/trim_or_null.dart';
import 'recovery_reconciliation_provider.dart';
import 'server_provider.dart';
import 'shell_terminal_provider.dart';
import 'telemetry_settings_provider.dart';
import '../services/desktop_runtime_warmup.dart';
import '../services/desktop_update_service.dart';
import '../services/device_identity_service.dart';

final desktopStartupActionsProvider = Provider<DesktopStartupActions>(
  DesktopStartupActions.new,
);

typedef DesktopUpdateChecker = Future<void> Function();

final desktopUpdateCheckerProvider = Provider<DesktopUpdateChecker>((ref) {
  return ref.read(desktopUpdateControllerProvider.notifier).check;
});

typedef DesktopRuntimeWarmup = Future<void> Function();

final desktopRuntimeWarmupProvider = Provider<DesktopRuntimeWarmup>(
  (ref) => warmupDesktopPythonRuntime,
);

/// Hydrates analytics context from the production store. Injectable so
/// widget tests never touch the real identity file or database.
typedef AnalyticsContextHydrator = Future<void> Function();

final analyticsContextHydratorProvider = Provider<AnalyticsContextHydrator>((
  ref,
) {
  return () => hydrateAnalyticsContext(
    preferences: ref.read(appPreferencesRepositoryProvider),
    loadIdentity: ref.read(deviceIdentityServiceProvider).loadOrCreate,
  );
});

/// Owns non-UI desktop startup work triggered after the shell is mounted.
class DesktopStartupActions {
  DesktopStartupActions(this._ref);

  final Ref _ref;

  /// Whether this launch already ran the telemetry sync below.
  /// `app_started` reports once per launch, between `main()` and this.
  bool _telemetrySyncDidRun = false;

  Future<void> checkForDesktopUpdates() {
    return _ref.read(desktopUpdateCheckerProvider)();
  }

  /// Fills the live analytics backends with stored production values.
  ///
  /// Runs after unlock, when the encrypted database is readable. Fail-closed
  /// inside: hydration degrades to the static context rather than surfacing.
  Future<void> hydrateAnalyticsContext() {
    return _ref.read(analyticsContextHydratorProvider)();
  }

  /// Applies the stored usage-reporting switch to the live service after
  /// unlock, then hydrates context and -- only when `main` did not already
  /// initialize and report pre-unlock -- reports a previous crash and the
  /// launch's `app_started`.
  ///
  /// The stored switch lives in the encrypted database, unreadable before
  /// unlock, so `main` runs the as-shipped init first and this applies the
  /// answer second: unasked reads as on, and an explicit off silences the
  /// initialized service with no further event and no hydration. Runs once
  /// per launch. Never throws: reporting must never break the shell it
  /// observes.
  Future<void> syncTelemetryEnabled() async {
    if (_telemetrySyncDidRun) {
      return;
    }
    _telemetrySyncDidRun = true;
    try {
      final service = _ref.read(appAnalyticsServiceProvider);
      final wasInitialized = service.isInitialized;
      final enabled = await _ref
          .read(telemetrySettingsProvider.notifier)
          .syncFromStored();
      if (!enabled) {
        return;
      }
      if (!wasInitialized) {
        await service.initialize();
        try {
          final crashStore = FileCrashMarkerStore(
            await resolveAppDataDirectory(),
          );
          reportPreviousSessionCrash(
            reader: crashStore.read,
            eraser: crashStore.erase,
          );
        } on Exception catch (error) {
          if (kDebugMode) {
            debugPrint(
              'Analytics crash report skipped; staying on schedule: $error',
            );
          }
        } on StateError catch (error) {
          if (kDebugMode) {
            debugPrint(
              'Analytics crash report skipped; staying on schedule: $error',
            );
          }
        }
        service.trackAppStarted();
      }
      await _ref.read(analyticsContextHydratorProvider)();
    } on Exception catch (error) {
      if (kDebugMode) {
        debugPrint('Telemetry launch sync skipped; startup continues: $error');
      }
    } on StateError catch (error) {
      if (kDebugMode) {
        debugPrint('Telemetry launch sync skipped; startup continues: $error');
      }
    }
  }

  Future<void> preloadPythonRuntime() async {
    try {
      await _ref.read(desktopRuntimeWarmupProvider)();
    } on FileSystemException {
      // Runtime warmup is an optimisation; a user-initiated engine action can
      // surface an actionable data-directory failure later.
    } on ArgumentError {
      // Runtime warmup is an optimisation; later engine work surfaces the
      // bridge's detailed loader diagnostics.
    } on UnsupportedError {
      // Runtime warmup is an optimisation; later engine work surfaces the
      // bridge's detailed loader diagnostics.
    }
  }

  /// Reconciles operations interrupted by an earlier crash. Runs once per
  /// launch, after unlock. Never throws: recovery must never break startup.
  ///
  /// Each `pending_remote` journal entry is an operation that never reported
  /// back. Interrupted deploys converge server-side through the reconcile
  /// operation; interrupted restores inspect their exact target, staging an
  /// orphan for review when one is found. Entries the pass cannot route or
  /// reach stay pending for the next launch.
  Future<void> reconcileInterruptedOperations() async {
    if (_reconcileDidRun) {
      return;
    }
    _reconcileDidRun = true;
    try {
      final journal = _ref.read(appReleaseRepositoryProvider);
      final pending = await journal.listPendingJournal(limit: 100);
      for (final entry in pending) {
        try {
          await _reconcileJournalEntry(entry);
        } on Exception catch (error) {
          if (kDebugMode) {
            debugPrint('Recovery skipped ${entry.id}: $error');
          }
        } on StateError catch (error) {
          if (kDebugMode) {
            debugPrint('Recovery skipped ${entry.id}: $error');
          }
        }
      }
    } on Exception catch (error) {
      if (kDebugMode) {
        debugPrint('Recovery pass skipped; startup continues: $error');
      }
    } on StateError catch (error) {
      if (kDebugMode) {
        debugPrint('Recovery pass skipped; startup continues: $error');
      }
    }
  }

  bool _reconcileDidRun = false;

  Future<void> _reconcileJournalEntry(
    ProjectManagedOperationJournalRecord entry,
  ) async {
    final isReleaseOp =
        entry.surface == 'app' &&
        (entry.operationType == 'run' || entry.operationType == 'rollback');
    final isRestoreOp =
        entry.surface == 'backup' && entry.operationType == 'restore_run_now';
    if (!isReleaseOp && !isRestoreOp) {
      return;
    }
    final project = await _ref
        .read(projectRepositoryProvider)
        .readProject(entry.projectId);
    final servers = await _ref.read(serverRepositoryProvider).listServers();
    Server? server;
    for (final candidate in servers) {
      if (candidate.id == entry.serverId) {
        server = candidate;
      }
    }
    if (project == null || server == null) {
      await _ref
          .read(appReleaseRepositoryProvider)
          .updateJournalStatus(
            id: entry.id,
            status: 'failed',
            errorMessage:
                'The project or server is no longer saved; nothing to recover.',
          );
      return;
    }
    final resolvedServer = server;
    final resolveConnection = _ref.read(
      serverConnectionPayloadResolverProvider,
    );
    final connection = await resolveConnection(resolvedServer);
    if (connection == null) {
      return;
    }
    if (isReleaseOp) {
      await _reconcileInterruptedRelease(
        entry,
        project,
        resolvedServer,
        connection,
      );
    } else {
      await _reconcileInterruptedRestore(
        entry,
        project,
        resolvedServer,
        connection,
      );
    }
  }

  Future<void> _reconcileInterruptedRelease(
    ProjectManagedOperationJournalRecord entry,
    Project project,
    Server server,
    Map<String, dynamic> connection,
  ) async {
    final result = await _ref
        .read(sshServiceProvider)
        .runWorkflow(
          workflowId: 'app',
          operationId: 'reconcile',
          connection: connection,
          params: <String, dynamic>{
            'dry_run': false,
            'settings': <String, dynamic>{
              'project_slug': slugifyProjectName(
                project.name,
                fallback: 'project-app',
              ),
            },
          },
        );
    switch (result) {
      case Ok<Map<String, dynamic>>(:final value):
        if (value['status'] != 'success') {
          return;
        }
        final disposition = value['disposition']?.toString() ?? 'unknown';
        await _ref
            .read(appReleaseRepositoryProvider)
            .updateJournalStatus(
              id: entry.id,
              status: 'failed',
              errorMessage:
                  'Deploy was interrupted. Recovery converged the release: $disposition.',
            );
        _ref
            .read(shellTerminalControllerProvider)
            .writeLine(
              'Recovered interrupted deploy for ${project.name}: $disposition.',
              source: 'recovery',
              taskType: 'deploy',
            );
      case Err<Map<String, dynamic>>():
        return;
    }
  }

  Future<void> _reconcileInterruptedRestore(
    ProjectManagedOperationJournalRecord entry,
    Project project,
    Server server,
    Map<String, dynamic> connection,
  ) async {
    final request = _journalRequest(entry);
    final remoteName = trimOrNull(request['target_database_name']?.toString());
    if (remoteName == null) {
      await _ref
          .read(appReleaseRepositoryProvider)
          .updateJournalStatus(
            id: entry.id,
            status: 'failed',
            errorMessage: 'The restore recovery data is incomplete.',
          );
      return;
    }
    final logicalName = logicalManagedPostgresName(
      projectName: project.name,
      remoteName: remoteName,
    );
    final result = await _ref
        .read(sshServiceProvider)
        .runWorkflow(
          workflowId: 'postgres',
          operationId: 'restore_reconcile',
          connection: connection,
          params: <String, dynamic>{
            'dry_run': false,
            'settings': buildManagedPostgresProjectSettings(
              projectName: project.name,
              config: server.postgresConfig,
              overrides: <String, dynamic>{
                'database_name': logicalName,
                'reconcile_action': 'inspect',
              },
            ),
          },
        );
    switch (result) {
      case Ok<Map<String, dynamic>>(:final value):
        if (value['status'] != 'success') {
          return;
        }
        await _stageRestoreOutcome(entry, project, server, value);
      case Err<Map<String, dynamic>>():
        return;
    }
  }

  Future<void> _stageRestoreOutcome(
    ProjectManagedOperationJournalRecord entry,
    Project project,
    Server server,
    Map<String, dynamic> response,
  ) async {
    final verdict = response['verdict']?.toString();
    if (verdict == 'orphaned') {
      _ref
          .read(pendingRestoreOrphansProvider.notifier)
          .stageOrphan(
            PendingRestoreOrphan(
              journalId: entry.id,
              projectId: project.id,
              serverId: server.id,
              projectName: project.name,
              database:
                  response['database']?.toString() ??
                  logicalManagedPostgresName(
                    projectName: project.name,
                    remoteName: response['database_name']?.toString() ?? '',
                  ),
              databaseName: response['database_name']?.toString() ?? '',
            ),
          );
      return;
    }
    await _ref
        .read(appReleaseRepositoryProvider)
        .updateJournalStatus(
          id: entry.id,
          status: 'failed',
          errorMessage:
              'Restore was interrupted. Recovery inspected the target: ${verdict ?? 'unknown'}.',
        );
  }

  Map<String, dynamic> _journalRequest(
    ProjectManagedOperationJournalRecord entry,
  ) {
    final raw = entry.requestJson;
    if (raw == null || raw.trim().isEmpty) {
      return const <String, dynamic>{};
    }
    try {
      return mapFrom(jsonDecode(raw));
    } on FormatException {
      return const <String, dynamic>{};
    }
  }
}
