import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../data/local/app_release_repository.dart';
import '../data/local/project_repository.dart';
import '../models/result.dart';
import '../services/project_database_settings.dart';
import 'server_provider.dart';
import 'shell_terminal_provider.dart';

/// A restore target left present without an ownership record.
///
/// Found by the startup recovery pass when a `restore_run_now` journal entry
/// never reported back. Adopting registers it with the project; dropping
/// deletes exactly this database so its name can be retried.
class PendingRestoreOrphan {
  const PendingRestoreOrphan({
    required this.journalId,
    required this.projectId,
    required this.serverId,
    required this.projectName,
    required this.database,
    required this.databaseName,
  });

  /// The pending journal entry that staged this orphan.
  final String journalId;
  final String projectId;
  final String serverId;
  final String projectName;

  /// The logical name the user chose.
  final String database;

  /// The remote `dd_<project>_<name>` database on the server.
  final String databaseName;
}

/// Restore targets awaiting an adopt-or-drop decision, oldest first.
///
/// Staged by the startup recovery pass; cleared as each orphan resolves.
/// In-memory by design: an unresolved orphan is re-detected on the next
/// launch, so dismissing the dialog never loses it.
final pendingRestoreOrphansProvider =
    NotifierProvider<PendingRestoreOrphansNotifier, List<PendingRestoreOrphan>>(
      PendingRestoreOrphansNotifier.new,
    );

class PendingRestoreOrphansNotifier
    extends Notifier<List<PendingRestoreOrphan>> {
  @override
  List<PendingRestoreOrphan> build() => const [];

  /// Adds [orphan] unless the same database is already staged.
  void stageOrphan(PendingRestoreOrphan orphan) {
    if (state.any(
      (staged) =>
          staged.projectId == orphan.projectId &&
          staged.databaseName == orphan.databaseName,
    )) {
      return;
    }
    state = [...state, orphan];
  }

  void clearOrphan({required String projectId, required String databaseName}) {
    state = [
      for (final staged in state)
        if (staged.projectId != projectId ||
            staged.databaseName != databaseName)
          staged,
    ];
  }

  /// Adopts or drops [orphan], returning an error message on failure.
  ///
  /// Null means the orphan resolved and left the staged list. The engine
  /// re-verifies orphanhood before acting, so a database that changed
  /// since inspection fails safe instead of acting on stale state.
  Future<String?> resolveOrphan(
    PendingRestoreOrphan orphan, {
    required bool adopt,
  }) async {
    final project = await ref
        .read(projectRepositoryProvider)
        .readProject(orphan.projectId);
    final servers = await ref.read(serverRepositoryProvider).listServers();
    Server? server;
    for (final candidate in servers) {
      if (candidate.id == orphan.serverId) {
        server = candidate;
      }
    }
    if (project == null || server == null) {
      return 'This project or server is no longer saved.';
    }
    final resolveConnection = ref.read(serverConnectionPayloadResolverProvider);
    final connection = await resolveConnection(server);
    if (connection == null) {
      return 'Server credentials are incomplete. Reconnect and try again.';
    }
    final action = adopt ? 'adopt' : 'drop';
    final result = await ref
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
                'database_name': orphan.database,
                'reconcile_action': action,
              },
            ),
          },
        );
    if (result case Ok(:final value)) {
      return _resolveFromResponse(orphan, value, adopt: adopt);
    }
    return 'Could not reach the server. Try again.';
  }

  Future<String?> _resolveFromResponse(
    PendingRestoreOrphan orphan,
    Map<String, dynamic> response, {
    required bool adopt,
  }) async {
    if (response['status'] != 'success') {
      final message = response['msg']?.toString().trim();
      if (message != null && message.isNotEmpty) {
        return message;
      }
      return adopt
          ? 'Could not adopt ${orphan.database}.'
          : 'Could not drop ${orphan.database}.';
    }
    clearOrphan(projectId: orphan.projectId, databaseName: orphan.databaseName);
    await ref
        .read(appReleaseRepositoryProvider)
        .updateJournalStatus(
          id: orphan.journalId,
          status: 'failed',
          errorMessage:
              'Restore was interrupted. The orphaned target was ${adopt ? 'adopted' : 'dropped'}.',
        );
    ref
        .read(shellTerminalControllerProvider)
        .writeLine(
          'Restore target ${orphan.databaseName} ${adopt ? 'adopted' : 'dropped'}.',
          source: 'recovery',
          taskType: 'restore',
        );
    return null;
  }
}
