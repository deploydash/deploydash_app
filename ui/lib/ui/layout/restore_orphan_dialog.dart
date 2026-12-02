import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:material_ui/material_ui.dart';

import '../../providers/recovery_reconciliation_provider.dart';
import '../system/app_dialogs.dart';

/// Guided choice for a restore target left orphaned by a crash.
///
/// The database exists on the server but has no ownership record, so its
/// name cannot be retried yet. Adopting registers it with the project;
/// dropping deletes exactly that database. Dropping asks for explicit
/// confirmation first; either action reports failures inline and stays
/// open so the decision can be retried or deferred.
class RestoreOrphanDialog extends ConsumerStatefulWidget {
  const RestoreOrphanDialog({super.key, required this.orphan});

  final PendingRestoreOrphan orphan;

  @override
  ConsumerState<RestoreOrphanDialog> createState() =>
      _RestoreOrphanDialogState();
}

class _RestoreOrphanDialogState extends ConsumerState<RestoreOrphanDialog> {
  bool _working = false;
  String? _error;

  Future<void> _resolve(bool adopt) async {
    setState(() {
      _working = true;
      _error = null;
    });
    final error = await ref
        .read(pendingRestoreOrphansProvider.notifier)
        .resolveOrphan(widget.orphan, adopt: adopt);
    if (!mounted) {
      return;
    }
    if (error != null) {
      setState(() {
        _working = false;
        _error = error;
      });
      return;
    }
    Navigator.of(context).pop(true);
  }

  Future<void> _confirmDrop() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AppDestructiveConfirmDialog(
        key: const Key('restore-orphan-drop-confirm-dialog'),
        title: 'Delete ${widget.orphan.databaseName}?',
        description:
            'This deletes the database from the server. It cannot be undone.',
        confirmLabel: 'Delete',
        confirmButtonKey: const Key('restore-orphan-drop-confirm-button'),
      ),
    );
    if (confirmed == true && mounted) {
      await _resolve(false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final orphan = widget.orphan;
    return AppDialogScaffold(
      key: const Key('restore-orphan-dialog'),
      title: 'Review interrupted restore',
      description:
          'The restore of ${orphan.database} for ${orphan.projectName} was '
          'interrupted.',
      actions: [
        TextButton(
          key: const Key('restore-orphan-later-button'),
          onPressed: _working ? null : () => Navigator.of(context).pop(false),
          child: const Text('Later'),
        ),
      ],
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SelectableText(
            '${orphan.databaseName} exists on the server but is not '
            'registered, so its name cannot be used again yet.',
          ),
          const SizedBox(height: 16),
          if (_error != null) ...[
            Text(
              _error!,
              key: const Key('restore-orphan-error-text'),
              style: TextStyle(color: Theme.of(context).colorScheme.error),
            ),
            const SizedBox(height: 16),
          ],
          _RestoreOrphanChoice(
            title: 'Adopt it',
            description:
                'Keep the database and register it with ${orphan.projectName}.',
            buttonLabel: 'Adopt',
            buttonKey: const Key('restore-orphan-adopt-button'),
            filled: true,
            onPressed: _working ? null : () => _resolve(true),
          ),
          const SizedBox(height: 12),
          _RestoreOrphanChoice(
            title: 'Drop it',
            description:
                'Delete ${orphan.databaseName} so ${orphan.database} can be '
                'restored again.',
            buttonLabel: 'Drop',
            buttonKey: const Key('restore-orphan-drop-button'),
            filled: false,
            onPressed: _working ? null : _confirmDrop,
          ),
        ],
      ),
    );
  }
}

class _RestoreOrphanChoice extends StatelessWidget {
  const _RestoreOrphanChoice({
    required this.title,
    required this.description,
    required this.buttonLabel,
    required this.buttonKey,
    required this.filled,
    required this.onPressed,
  });

  final String title;
  final String description;
  final String buttonLabel;
  final Key buttonKey;
  final bool filled;
  final VoidCallback? onPressed;

  @override
  Widget build(BuildContext context) {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(title, style: Theme.of(context).textTheme.titleSmall),
              const SizedBox(height: 4),
              Text(description),
            ],
          ),
        ),
        const SizedBox(width: 16),
        SizedBox(
          width: 96,
          child: filled
              ? FilledButton(
                  key: buttonKey,
                  onPressed: onPressed,
                  child: Text(buttonLabel),
                )
              : OutlinedButton(
                  key: buttonKey,
                  onPressed: onPressed,
                  child: Text(buttonLabel),
                ),
        ),
      ],
    );
  }
}
