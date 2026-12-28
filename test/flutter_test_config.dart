import 'dart:async';

import 'package:package_info_plus/package_info_plus.dart';

import 'support/source_fixture.dart';

Future<void> testExecutable(FutureOr<void> Function() testMain) async {
  installSourceFixture();
  // 启动门禁（UpdateGate）会读当前版本号，测试里给一个固定值。
  PackageInfo.setMockInitialValues(
    appName: 'WinterPlayer',
    packageName: 'com.winterplayer.app',
    version: '2.0.7',
    buildNumber: '119',
    buildSignature: '',
  );
  await testMain();
}
