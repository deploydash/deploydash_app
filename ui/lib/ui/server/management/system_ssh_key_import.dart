import 'dart:io';

import 'package:path/path.dart' as path;

class ImportedSshKeyFile {
  const ImportedSshKeyFile({required this.fileName, required this.privateKey});

  final String fileName;
  final String privateKey;
}

/// Reads a user-picked SSH private key file.
///
/// Only the picked file is read: a same-name sibling `.pub` alongside it is
/// deliberately ignored. Nothing consumes an imported public half —
/// authentication needs the private key alone, and setup installs a
/// Deploy Dash-generated managed key instead of anything imported here.
Future<ImportedSshKeyFile> readImportedSshKeyFile(String filePath) async {
  final privateKey = await File(filePath).readAsString();
  final trimmedPrivateKey = privateKey.trim();
  if (trimmedPrivateKey.isEmpty) {
    throw const FormatException('The selected private key file is empty.');
  }

  return ImportedSshKeyFile(
    fileName: path.basename(filePath),
    privateKey: privateKey,
  );
}
