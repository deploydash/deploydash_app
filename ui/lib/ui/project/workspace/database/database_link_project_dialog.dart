part of '../../project_workspace.dart';

extension _DatabaseLinkProjectDialog on _DatabaseTabViewState {
  // coverage-gate: link_project_dialog
  Future<void> _showLinkProjectDialog({
    required Server server,
    required Project project,
    required List<Project> projects,
  }) async {
    final eligible =
        projects
            .where(
              (candidate) =>
                  candidate.id != project.id && candidate.serverId == server.id,
            )
            .toList(growable: false)
          ..sort((a, b) => a.name.compareTo(b.name));
    String? selectedPeerId;
    Project? selectedPeer() {
      for (final candidate in eligible) {
        if (candidate.id == selectedPeerId) {
          return candidate;
        }
      }
      return null;
    }

    await showDialog<void>(
      context: context,
      builder: (dialogContext) {
        return StatefulBuilder(
          builder: (context, setDialogState) {
            final peer = selectedPeer();
            return AppFormDialog(
              key: const Key('database-link-project-dialog'),
              title: 'Link a project',
              actions: [
                TextButton(
                  onPressed: () => Navigator.of(dialogContext).pop(),
                  child: const Text('Cancel'),
                ),
                FilledButton(
                  key: const Key('database-link-project-confirm-button'),
                  onPressed: peer == null
                      ? null
                      : () async {
                          Navigator.of(dialogContext).pop();
                          await _linkProjectWithPeer(
                            server: server,
                            project: project,
                            peer: peer,
                          );
                        },
                  child: const Text('Link project'),
                ),
              ],
              child: eligible.isEmpty
                  ? const Text('No other projects on this server yet.')
                  : AppFormSection(
                      children: [
                        AppSelectFormField<String>(
                          key: const Key('database-link-project-peer-dropdown'),
                          labelText: 'Project',
                          value: selectedPeerId,
                          items: eligible
                              .map(
                                (candidate) => DropdownMenuItem<String>(
                                  value: candidate.id,
                                  child: Text(candidate.name),
                                ),
                              )
                              .toList(growable: false),
                          onChanged: (value) {
                            setDialogState(() {
                              selectedPeerId = value;
                            });
                          },
                        ),
                        if (peer != null)
                          Text(
                            '${project.name} ↔ ${peer.name}',
                            style: Theme.of(context).textTheme.bodyMedium,
                          ),
                        Text(
                          'Linked projects join one private Docker network. '
                          'The link applies the next time each app or worker '
                          'deploys; running containers are unchanged until then.',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                      ],
                    ),
            );
          },
        );
      },
    );
  }

  Future<void> _linkProjectWithPeer({
    required Server server,
    required Project project,
    required Project peer,
  }) async {
    final projectId = project.id;
    final serverId = server.id;
    try {
      final repository = ref.read(projectNetworkTrustRepositoryProvider);
      final existing = await repository.listGroupsForProject(projectId);
      if (!isCurrentWorkspaceIds(projectId: projectId, serverId: serverId)) {
        return;
      }
      final pairIds = <String>{projectId, peer.id};
      final alreadyLinked = existing.any(
        (group) =>
            group.memberProjectIds.length == 2 &&
            pairIds.containsAll(group.memberProjectIds),
      );
      if (alreadyLinked) {
        if (!mounted) {
          return;
        }
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('Already linked.')));
        return;
      }
      await repository.linkProjects(
        serverId: serverId,
        projectIds: <String>[projectId, peer.id],
      );
      if (!isCurrentWorkspaceIds(projectId: projectId, serverId: serverId)) {
        return;
      }
      if (!mounted) {
        return;
      }
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(SnackBar(content: Text('Linked with ${peer.name}.')));
      await _refreshLinkedProjects(project: project, server: server);
    } catch (error) {
      if (!isCurrentWorkspaceIds(projectId: projectId, serverId: serverId)) {
        return;
      }
      _applyState(() {
        _setDatabaseErrorState(message: 'Could not link projects: $error');
      });
      _showDatabaseErrorAtTop();
    }
  }

  Future<void> _confirmRemoveProjectLink({
    required Server server,
    required Project project,
    required ProjectNetworkGroupRecord group,
    required List<String> otherMemberNames,
  }) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) {
        return AppDestructiveConfirmDialog(
          title: 'Remove this link?',
          confirmLabel: 'Remove link',
          description: otherMemberNames.length == 1
              ? '${project.name} will leave its private network with '
                    '${otherMemberNames.single}. Running containers keep '
                    'their attachment until the next deploy.'
              : '${project.name} will leave ${group.displayName}. Running '
                    'containers keep their attachment until the next deploy.',
        );
      },
    );
    if (confirmed != true) {
      return;
    }
    final projectId = project.id;
    final serverId = server.id;
    try {
      await ref
          .read(projectNetworkTrustRepositoryProvider)
          .removeProjectFromGroup(groupId: group.id, projectId: projectId);
      if (!isCurrentWorkspaceIds(projectId: projectId, serverId: serverId)) {
        return;
      }
      if (!mounted) {
        return;
      }
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('Link removed.')));
      await _refreshLinkedProjects(project: project, server: server);
    } catch (error) {
      if (!isCurrentWorkspaceIds(projectId: projectId, serverId: serverId)) {
        return;
      }
      _applyState(() {
        _setDatabaseErrorState(message: 'Could not remove link: $error');
      });
      _showDatabaseErrorAtTop();
    }
  }
  // end coverage-gate
}
