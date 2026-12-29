import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../app_device.dart';
import '../app_language.dart';
import '../app_update.dart';
import '../core_bridge.dart';
import '../local_store.dart';
import 'app_scope.dart';
import 'modules/module_update_prompt.dart';
import 'widgets/focus_ring.dart';

var _backgroundStarted = false;
var _telemetryReported = false;
var _announcementChecked = false;
const _manualCooldown = Duration(seconds: 30);
DateTime? _lastManualCheck;
AppUpdate? _lastManualUpdate;

@visibleForTesting
void resetStartupTelemetryForTest() => _telemetryReported = false;

@visibleForTesting
void resetStartupAnnouncementForTest() => _announcementChecked = false;

Future<void> _sendStartupTelemetry(
  AppRepository repository,
  String appVersion,
) async {
  if (_telemetryReported) return;
  _telemetryReported = true;
  try {
    final data = Map<String, Object?>.from(await AppDevice.collectTelemetry());
    data['appVersion'] = appVersion;
    await repository.reportTelemetry(data);
  } catch (_) {}
}

enum _UpdateChoice { skip, dismiss, download, mirrorDownload }

void startBackgroundStartupTasks(BuildContext context, LocalStore store) {
  final repository = AppScope.of(context).repository;
  repository.bundledUpdates.start();
  if (_backgroundStarted) return;
  _backgroundStarted = true;
}

Future<void> runStartupChecks(
  BuildContext context,
  LocalStore store, {
  bool checkModules = true,
}) async {
  startBackgroundStartupTasks(context, store);
  if (checkModules && context.mounted) {
    await checkModuleUpdatesAtStartup(context, store);
  }
}

Future<void> checkUpdateManually(BuildContext context) async {
  final repository = AppScope.of(context).repository;
  final messenger = ScaffoldMessenger.of(context);
  final String current;
  final AppUpdate? update;
  try {
    current = await currentAppVersion();
    final last = _lastManualCheck;
    if (last != null && DateTime.now().difference(last) < _manualCooldown) {
      update = _lastManualUpdate;
    } else {
      update = await repository.checkUpdate(current);
      _lastManualCheck = DateTime.now();
      _lastManualUpdate = update;
    }
  } catch (failure) {
    messenger.showSnackBar(
      SnackBar(
        content: Text(switch (failure) {
          AppFailure() when failure.rawMessage.startsWith('检查更新失败：') =>
            failure.message,
          AppFailure() => tr('检查更新失败：{0}', [failure]),
          _ => tr('检查更新失败，请稍后再试'),
        }),
      ),
    );
    return;
  }
  if (update == null) {
    messenger.showSnackBar(SnackBar(content: Text(tr('已是最新版本'))));
    return;
  }
  if (!context.mounted) return;
  final choice = await _askUpdate(context, current, update, manual: true);
  if (!context.mounted) return;
  if (choice == _UpdateChoice.mirrorDownload) {
    await _openMirrorDownload(context, update);
  } else if (choice == _UpdateChoice.download) {
    await _openRelease(context, update.url);
  }
}

Future<_UpdateChoice?> _askUpdate(
  BuildContext context,
  String current,
  AppUpdate update, {
  required bool manual,
}) {
  final hasDirect = update.downloadUrl.isNotEmpty;
  return showDialog<_UpdateChoice>(
    context: context,
    builder: (dialogContext) => AlertDialog(
      title: Text(tr('发现新版本 {0}', [update.version])),
      content: Text(
        manual
            ? tr('当前版本 {0}。', [current])
            : tr('当前版本 {0}。选「忽略此版本」后不再提示该版本。', [current]),
      ),
      actions: [
        for (final (choice, label) in [
          if (!manual) (_UpdateChoice.skip, tr('忽略此版本')),
          (_UpdateChoice.dismiss, tr('忽略')),
          if (hasDirect) (_UpdateChoice.download, tr('GitHub 发布页')),
        ])
          FocusRing(
            child: TextButton(
              onPressed: () => Navigator.pop(dialogContext, choice),
              child: Text(label),
            ),
          ),
        FocusRing(
          child: FilledButton(
            autofocus: true,
            onPressed: () => Navigator.pop(
              dialogContext,
              hasDirect ? _UpdateChoice.mirrorDownload : _UpdateChoice.download,
            ),
            child: Text(hasDirect ? tr('加速下载') : tr('更新')),
          ),
        ),
      ],
    ),
  );
}

Future<void> _openMirrorDownload(BuildContext context, AppUpdate update) async {
  final repository = AppScope.of(context).repository;
  final messenger = ScaffoldMessenger.of(context);
  messenger
    ..hideCurrentSnackBar()
    ..showSnackBar(SnackBar(content: Text(tr('正在选择可用镜像…'))));
  try {
    final resolved = await repository.resolveUpdateDownload(update.downloadUrl);
    if (!context.mounted) return;
    messenger.hideCurrentSnackBar();
    await _openRelease(context, resolved);
  } catch (_) {
    if (!context.mounted) return;
    messenger
      ..hideCurrentSnackBar()
      ..showSnackBar(SnackBar(content: Text(tr('镜像暂不可用，已改为打开 GitHub 发布页'))));
    await _openRelease(context, update.url);
  }
}

Future<void> _openRelease(BuildContext context, String url) async {
  final opened = await launchUrl(
    Uri.parse(url),
    mode: LaunchMode.externalApplication,
  ).catchError((_) => false);
  if (opened) return;
  await Clipboard.setData(ClipboardData(text: url));
  if (context.mounted) {
    ScaffoldMessenger.of(
      context,
    ).showSnackBar(SnackBar(content: Text(tr('无法打开浏览器，链接已复制'))));
  }
}

/// 启动门禁：必须连上更新服务器才能继续使用，连不上只给退出（和重试）。
class UpdateGate extends StatefulWidget {
  const UpdateGate({super.key, required this.store, required this.child});

  final LocalStore store;
  final Widget child;

  @override
  State<UpdateGate> createState() => _UpdateGateState();
}

class _UpdateGateState extends State<UpdateGate> {
  var _started = false;
  var _checking = true;
  var _failed = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _check();
  }

  Future<void> _check() async {
    setState(() {
      _checking = true;
      _failed = false;
    });
    final scope = AppScope.of(context);
    final repository = scope.repository;
    String current;
    try {
      current = await currentAppVersion();
    } catch (_) {
      current = scope.version;
    }
    final AppUpdate? update;
    try {
      update = await repository.checkUpdate(current);
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _checking = false;
        _failed = true;
      });
      return;
    }
    if (!mounted) return;
    setState(() => _checking = false);
    unawaited(_sendStartupTelemetry(repository, current));
    if (update != null && update.version != widget.store.ignoredUpdate) {
      final choice = await _askUpdate(context, current, update, manual: false);
      if (!mounted) return;
      switch (choice) {
        case _UpdateChoice.skip:
          await widget.store.setIgnoredUpdate(update.version);
        case _UpdateChoice.download:
          await _openRelease(context, update.url);
        case _UpdateChoice.mirrorDownload:
          await _openMirrorDownload(context, update);
        case _UpdateChoice.dismiss || null:
          break;
      }
    }
    if (!mounted) return;
    await _checkAndShowAnnouncement(context, repository, widget.store);
  }

  @override
  Widget build(BuildContext context) {
    if (_checking) {
      return Scaffold(
        body: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            spacing: 20,
            children: [
              const CircularProgressIndicator(),
              Text(
                tr('正在检查更新'),
                style: Theme.of(context).textTheme.titleMedium,
              ),
            ],
          ),
        ),
      );
    }
    if (_failed) {
      return Scaffold(
        body: SafeArea(
          child: Center(
            child: Padding(
              padding: const EdgeInsets.all(32),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                spacing: 20,
                children: [
                  Icon(
                    Icons.cloud_off_rounded,
                    size: 56,
                    color: Theme.of(context).colorScheme.onSurfaceVariant,
                  ),
                  Text(
                    tr('无法连接更新服务器'),
                    textAlign: TextAlign.center,
                    style: Theme.of(context).textTheme.titleLarge,
                  ),
                  FilledButton(onPressed: _exit, child: Text(tr('退出'))),
                  TextButton(onPressed: _check, child: Text(tr('重试'))),
                ],
              ),
            ),
          ),
        ),
      );
    }
    return widget.child;
  }

  void _exit() => SystemNavigator.pop();
}

Future<void> _checkAndShowAnnouncement(
  BuildContext context,
  AppRepository repository,
  LocalStore store,
) async {
  if (_announcementChecked) return;
  _announcementChecked = true;
  final AppAnnouncement? announcement;
  try {
    announcement = await repository.fetchAnnouncement();
  } catch (_) {
    return;
  }
  if (announcement == null || !context.mounted) return;
  if (!announcement.blocking &&
      announcement.showOnce &&
      store.dismissedAnnouncement == announcement.id) {
    return;
  }
  await showAnnouncementDialog(context, announcement, store: store);
}

Future<void> showAnnouncementDialog(
  BuildContext context,
  AppAnnouncement announcement, {
  LocalStore? store,
}) async {
  final hasLink = announcement.linkUrl.isNotEmpty;
  final linkLabel = announcement.linkLabel.isNotEmpty
      ? announcement.linkLabel
      : tr('查看详情');
  final title = announcement.title.isNotEmpty ? announcement.title : tr('公告');
  await showDialog<void>(
    context: context,
    barrierDismissible: !announcement.blocking,
    builder: (dialogContext) => PopScope(
      canPop: !announcement.blocking,
      child: AlertDialog(
        title: Text(title),
        content: SingleChildScrollView(
          child: SelectableText(announcement.content),
        ),
        actions: [
          if (hasLink)
            FocusRing(
              child: TextButton(
                onPressed: () {
                  unawaited(_openRelease(dialogContext, announcement.linkUrl));
                  if (!announcement.blocking) {
                    Navigator.pop(dialogContext);
                  }
                },
                child: Text(linkLabel),
              ),
            ),
          FocusRing(
            child: FilledButton(
              autofocus: true,
              onPressed: announcement.blocking
                  ? SystemNavigator.pop
                  : () => Navigator.pop(dialogContext),
              child: Text(announcement.blocking ? tr('退出') : tr('我知道了')),
            ),
          ),
        ],
      ),
    ),
  );
  if (!announcement.blocking && announcement.showOnce && store != null) {
    await store.setDismissedAnnouncement(announcement.id);
  }
}
