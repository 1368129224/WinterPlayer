import 'package:package_info_plus/package_info_plus.dart';

const appBuildChannel = String.fromEnvironment('BUILD_CHANNEL');

class AppUpdate {
  const AppUpdate({
    required this.version,
    required this.url,
    this.downloadUrl = '',
  });
  final String version;
  final String url;
  final String downloadUrl;
}

class AppAnnouncement {
  const AppAnnouncement({
    required this.id,
    required this.title,
    required this.content,
    this.linkUrl = '',
    this.linkLabel = '',
    this.showOnce = true,
    this.blocking = false,
  });

  final String id;
  final String title;
  final String content;
  final String linkUrl;
  final String linkLabel;
  final bool showOnce;
  final bool blocking;
}

int baseBuildNumber(String buildNumber) =>
    (int.tryParse(buildNumber) ?? 0) % 1000;

String formatDisplayVersion(
  String version, {
  String channel = appBuildChannel,
}) {
  final trimmedVersion = version.trim();
  if (trimmedVersion.isEmpty) return '';
  final trimmedChannel = channel.trim();
  if (trimmedChannel.isEmpty) return trimmedVersion;
  return '$trimmedVersion ($trimmedChannel)';
}

Future<String> currentAppVersion() async {
  final info = await PackageInfo.fromPlatform();
  return '${info.version}+${baseBuildNumber(info.buildNumber)}';
}
