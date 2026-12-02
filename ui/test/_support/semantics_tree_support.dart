import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';

SemanticsNode _semanticsRoot(WidgetTester tester) =>
    // ignore: deprecated_member_use
    tester.binding.pipelineOwner.semanticsOwner!.rootSemanticsNode!;

/// Whether the semantics tree holds an editable text field named [label].
///
/// Widget tests cannot query AT-SPI, so this walks the tree the embedder
/// reads. Uses `tester.binding.pipelineOwner`: the suggested
/// `rootPipelineOwner` has no semantics owner in widget tests (verified by
/// crash), and Flutter's own semantics tests use the same call.
bool semanticsTreeHasLabeledTextField(WidgetTester tester, String label) {
  var found = false;
  bool visit(SemanticsNode node) {
    if (node.flagsCollection.isTextField && node.label == label) {
      found = true;
    }
    node.visitChildren(visit);
    return true;
  }

  visit(_semanticsRoot(tester));
  return found;
}

/// Labels of every node carrying a tap action, for merge assertions.
List<String> tappableSemanticsLabels(WidgetTester tester) {
  final labels = <String>[];
  bool visit(SemanticsNode node) {
    if (node.getSemanticsData().hasAction(SemanticsAction.tap)) {
      labels.add(node.label);
    }
    node.visitChildren(visit);
    return true;
  }

  visit(_semanticsRoot(tester));
  return labels;
}
