import 'package:duanju_app/app_device.dart';
import 'package:duanju_app/app_update.dart';
import 'package:duanju_app/core_bridge.dart';
import 'package:duanju_app/models.dart';
import 'package:duanju_app/ui/app_scope.dart';
import 'package:duanju_app/ui/update_prompt.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fakes.dart';

class _AnnouncementTestRepo extends AppRepository {
  _AnnouncementTestRepo({this.announcement});

  final AppAnnouncement? announcement;
  int announcementCalls = 0;

  @override
  Future<AppUpdate?> checkUpdate(String version) async => null;

  @override
  Future<AppAnnouncement?> fetchAnnouncement() async {
    announcementCalls++;
    return announcement;
  }

  @override
  Future<void> initialize() async {}

  @override
  Future<CatalogPage> catalog(
    String source, {
    int page = 1,
    String query = '',
    String category = '',
    String lane = '',
    bool force = false,
  }) async => throw UnimplementedError();

  @override
  Future<CatalogPage> cached(String source, {String category = ''}) async =>
      throw UnimplementedError();

  @override
  Future<CoverAsset> cover(Drama drama, {bool force = false}) async =>
      throw UnimplementedError();

  @override
  Future<DramaDetail> detail(Drama drama) async => throw UnimplementedError();

  @override
  Future<PlaybackPlan> resolve(
    Drama drama,
    Episode episode, {
    int quality = 0,
  }) async => throw UnimplementedError();

  @override
  Future<PlaybackPlan> fallback(PlaybackPlan current) async =>
      throw UnimplementedError();

  @override
  Future<void> cancelPlayback() async {}

  @override
  Future<void> release(String session) async {}
}

void main() {
  setUp(() {
    resetStartupTelemetryForTest();
    resetStartupAnnouncementForTest();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
          AppDevice.channel,
          (call) async =>
              call.method == 'telemetry' ? <String, Object?>{} : null,
        );
  });

  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(AppDevice.channel, null);
  });

  test('拆分架构 APK 的版本号还原为构建号', () {
    expect(baseBuildNumber('101'), 101);
    expect(baseBuildNumber('2101'), 101);
    expect(baseBuildNumber('4101'), 101);
    expect(baseBuildNumber(''), 0);
  });

  test('展示版本号按需附加构建通道', () {
    expect(formatDisplayVersion('2.0.7', channel: ''), '2.0.7');
    expect(
      formatDisplayVersion(
        '2.0.7',
        channel: 'pre-release · 20261203 · 70c0876',
      ),
      '2.0.7 (pre-release · 20261203 · 70c0876)',
    );
    expect(formatDisplayVersion('', channel: 'pre-release'), '');
  });

  testWidgets('UpdateGate 检查更新后弹出公告并在关闭后记录已读', (tester) async {
    final store = await openStore();
    final repo = _AnnouncementTestRepo(
      announcement: const AppAnnouncement(
        id: 'ann-20261229',
        title: '系统通知',
        content: '欢迎使用最新版本',
        showOnce: true,
      ),
    );
    await tester.pumpWidget(
      AppScope(
        repository: repo,
        version: '2.0.7+119',
        child: MaterialApp(
          home: UpdateGate(
            store: store,
            child: const Scaffold(body: Text('主界面')),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(repo.announcementCalls, 1);
    expect(find.text('系统通知'), findsOneWidget);
    expect(find.text('欢迎使用最新版本'), findsOneWidget);
    expect(find.text('我知道了'), findsOneWidget);

    await tester.tap(find.text('我知道了'));
    await tester.pumpAndSettle();

    expect(find.text('系统通知'), findsNothing);
    expect(store.dismissedAnnouncement, 'ann-20261229');

    // 下次冷启动同一 showOnce 公告不再弹出
    resetStartupAnnouncementForTest();
    await tester.pumpWidget(
      AppScope(
        repository: repo,
        version: '2.0.7+119',
        child: MaterialApp(
          home: UpdateGate(
            key: const ValueKey('second-launch'),
            store: store,
            child: const Scaffold(body: Text('主界面')),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('系统通知'), findsNothing);
  });

  testWidgets('强制阻断公告只展示退出按钮且不标记已读', (tester) async {
    final store = await openStore();
    final repo = _AnnouncementTestRepo(
      announcement: const AppAnnouncement(
        id: 'ann-block',
        title: '停服维护',
        content: '请下载新版',
        blocking: true,
      ),
    );
    await tester.pumpWidget(
      AppScope(
        repository: repo,
        version: '2.0.7+119',
        child: MaterialApp(
          home: UpdateGate(
            store: store,
            child: const Scaffold(body: Text('主界面')),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('停服维护'), findsOneWidget);
    expect(find.text('退出'), findsOneWidget);
    expect(find.text('我知道了'), findsNothing);
    expect(store.dismissedAnnouncement, '');
  });
}
