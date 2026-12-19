import 'dart:io';

import 'package:ui/ui/server/management/system_ssh_key_import.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('ignores a sibling public key file', () async {
    final tempDirectory = await Directory.systemTemp.createTemp(
      'deploydash-ssh-import-',
    );
    addTearDown(() async {
      if (await tempDirectory.exists()) {
        await tempDirectory.delete(recursive: true);
      }
    });

    final privateKeyFile = File('${tempDirectory.path}/id_ed25519');
    await privateKeyFile.writeAsString('PRIVATE KEY\n');
    // Invalid UTF-8: any attempt to read this sibling throws, so the
    // import passing proves the sibling is never touched.
    await File(
      '${privateKeyFile.path}.pub',
    ).writeAsBytes(<int>[0xff, 0xfe, 0x00]);

    final imported = await readImportedSshKeyFile(privateKeyFile.path);

    expect(imported.fileName, 'id_ed25519');
    expect(imported.privateKey, 'PRIVATE KEY\n');
  });

  test('reads a private key', () async {
    final tempDirectory = await Directory.systemTemp.createTemp(
      'deploydash-ssh-import-',
    );
    addTearDown(() async {
      if (await tempDirectory.exists()) {
        await tempDirectory.delete(recursive: true);
      }
    });

    final privateKeyFile = File('${tempDirectory.path}/id_ed25519');
    await privateKeyFile.writeAsString('PRIVATE KEY\n');

    final imported = await readImportedSshKeyFile(privateKeyFile.path);

    expect(imported.fileName, 'id_ed25519');
    expect(imported.privateKey, 'PRIVATE KEY\n');
  });

  test('rejects an empty private key file', () async {
    final tempDirectory = await Directory.systemTemp.createTemp(
      'deploydash-ssh-import-',
    );
    addTearDown(() async {
      if (await tempDirectory.exists()) {
        await tempDirectory.delete(recursive: true);
      }
    });

    final privateKeyFile = File('${tempDirectory.path}/id_ed25519');
    await privateKeyFile.writeAsString('   \n');

    await expectLater(
      () => readImportedSshKeyFile(privateKeyFile.path),
      throwsA(
        isA<FormatException>().having(
          (error) => error.message,
          'message',
          'The selected private key file is empty.',
        ),
      ),
    );
  });
}
