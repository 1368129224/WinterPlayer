package core

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"time"
)

var nativeUpdateServer = ""

var nativeProjectURL = ""

var releaseMirrorPrefixes = []string{
	"https://gh-proxy.org/",
	"https://gh-proxy.com/",
	"https://edgeone.gh-proxy.org/",
	"https://ghfast.top/",
}

const releaseMirrorProbeTimeout = 6 * time.Second
const telemetryReportTimeout = 10 * time.Second
const announcementFetchTimeout = 8 * time.Second

var nativeAppVersionPattern = regexp.MustCompile(`^\d+\.\d+\.\d+\+(\d+)$`)
var nativeInstallIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)

type nativeUpdate struct {
	Available   bool   `json:"available"`
	Version     string `json:"version,omitempty"`
	URL         string `json:"url,omitempty"`
	DownloadURL string `json:"downloadUrl,omitempty"`
}

type nativeAnnouncement struct {
	Active    bool   `json:"active"`
	ID        string `json:"id,omitempty"`
	Title     string `json:"title,omitempty"`
	Content   string `json:"content,omitempty"`
	LinkURL   string `json:"linkUrl,omitempty"`
	LinkLabel string `json:"linkLabel,omitempty"`
	ShowOnce  bool   `json:"showOnce"`
	Blocking  bool   `json:"blocking"`
}

func nativeUpdateServers() []string {
	servers := []string{}
	for _, server := range strings.Split(nativeUpdateServer, ",") {
		if server = strings.TrimRight(strings.TrimSpace(server), "/"); server != "" {
			servers = append(servers, server)
		}
	}
	return servers
}

func nativeReleasePrefix() string {
	project := strings.TrimRight(strings.TrimSpace(nativeProjectURL), "/")
	if project == "" {
		return ""
	}
	return project + "/releases/"
}

func nativeAppBuildSlug() string { return "winterplayer" }

func nativeAppBuildNumber(version string) (int, bool) {
	match := nativeAppVersionPattern.FindStringSubmatch(version)
	if match == nil {
		return 0, false
	}
	number, err := strconv.Atoi(match[1])
	return number, err == nil
}

func (engine *nativeEngine) installID() (string, error) {
	engine.installIDMu.Lock()
	defer engine.installIDMu.Unlock()
	path := filepath.Join(engine.directory, "install-id")
	if data, err := os.ReadFile(path); err == nil && nativeInstallIDPattern.Match(data) {
		return string(data), nil
	}
	buffer := make([]byte, 16)
	if _, err := rand.Read(buffer); err != nil {
		return "", err
	}
	id := hex.EncodeToString(buffer)
	if err := writeNativeCacheFile(path, []byte(id)); err != nil {
		return "", err
	}
	return id, nil
}

func (engine *nativeEngine) checkUpdate(ctx context.Context, version string) (nativeUpdate, error) {
	current, valid := nativeAppBuildNumber(version)
	if !valid {
		return nativeUpdate{}, errors.New("应用版本号无效")
	}
	servers := nativeUpdateServers()
	if len(servers) == 0 {
		return nativeUpdate{}, errors.New("这个安装包没有配置更新服务器，无法检查更新")
	}
	var latest nativeUpdate
	var err error
	for _, server := range servers {
		if latest, err = engine.fetchLatest(ctx, server); err == nil || ctx.Err() != nil {
			break
		}
	}
	if err != nil {
		return nativeUpdate{}, fmt.Errorf("更新服务器请求失败：%w", err)
	}
	number, valid := nativeAppBuildNumber(latest.Version)
	if !valid {
		return nativeUpdate{}, errors.New("更新服务器没有返回有效的版本号")
	}
	if number <= current {
		return nativeUpdate{}, nil
	}
	prefix := nativeReleasePrefix()
	releaseURL := strings.TrimSpace(latest.URL)
	downloadURL := strings.TrimSpace(latest.DownloadURL)
	if prefix != "" {
		// 发布页仍在本项目 GitHub Releases 下：保持原有校验和镜像下载链接生成。
		if !strings.HasPrefix(releaseURL, prefix) {
			return nativeUpdate{}, errors.New("更新服务器返回的发布页不属于本项目，已忽略")
		}
		if downloadURL == "" {
			downloadURL = nativeReleaseDownloadURL(
				latest.Version,
				releaseURL,
				runtime.GOOS,
				runtime.GOARCH,
				isPortableWindows(),
			)
		}
	} else {
		// 未配置 PROJECT_URL：直接用更新服务器返回的地址，不再限制为 GitHub Releases。
		if releaseURL == "" {
			releaseURL = downloadURL
		}
		if releaseURL == "" {
			return nativeUpdate{}, errors.New("更新服务器没有返回发布页或下载地址")
		}
	}
	return nativeUpdate{
		Available:   true,
		Version:     latest.Version,
		URL:         releaseURL,
		DownloadURL: downloadURL,
	}, nil
}

func isPortableWindows() bool {
	if runtime.GOOS != "windows" {
		return false
	}
	executable, err := os.Executable()
	if err != nil {
		return false
	}
	info, err := os.Stat(filepath.Join(filepath.Dir(executable), "userdata"))
	return err == nil && info.IsDir()
}

func nativeReleaseAssetName(version, goos, goarch string, portable bool) string {
	slug := nativeAppBuildSlug()
	switch goos {
	case "android":
		switch goarch {
		case "arm64":
			return fmt.Sprintf("%s-%s-arm64-v8a.apk", slug, version)
		case "arm":
			return fmt.Sprintf("%s-%s-armeabi-v7a.apk", slug, version)
		case "amd64":
			return fmt.Sprintf("%s-%s-x86_64.apk", slug, version)
		}
	case "windows":
		if goarch == "amd64" {
			if portable {
				return fmt.Sprintf("%s-%s-windows-x64.zip", slug, version)
			}
			return fmt.Sprintf("%s-%s-windows-x64-setup.exe", slug, version)
		}
	case "darwin":
		return fmt.Sprintf("%s-%s-macos-universal.dmg", slug, version)
	case "ios":
		return fmt.Sprintf("%s-%s-ios-unsigned.ipa", slug, version)
	case "linux":
		if goarch == "amd64" {
			return fmt.Sprintf("%s-%s-linux-x86_64.AppImage", slug, version)
		}
	}
	return ""
}

func nativeReleaseTag(version, releaseURL string) string {
	prefix := nativeReleasePrefix() + "tag/"
	if strings.HasPrefix(releaseURL, prefix) {
		tag := strings.Trim(strings.TrimPrefix(releaseURL, prefix), "/")
		if tag != "" && !strings.Contains(tag, "/") {
			return tag
		}
	}
	return "app-v" + strings.ReplaceAll(version, "+", "-")
}

func nativeReleaseDownloadURL(version, releaseURL, goos, goarch string, portable bool) string {
	prefix := nativeReleasePrefix()
	if prefix == "" {
		return ""
	}
	asset := nativeReleaseAssetName(version, goos, goarch, portable)
	if asset == "" {
		return ""
	}
	tag := nativeReleaseTag(version, releaseURL)
	escapedAsset := strings.ReplaceAll(url.PathEscape(asset), "+", "%2B")
	return fmt.Sprintf("%sdownload/%s/%s", prefix, url.PathEscape(tag), escapedAsset)
}

func (engine *nativeEngine) resolveUpdateDownload(ctx context.Context, directURL string) (string, error) {
	prefix := nativeReleasePrefix()
	if prefix == "" {
		// 自建更新服务器：服务器返回的下载地址直接使用。
		return directURL, nil
	}
	if !strings.HasPrefix(directURL, prefix+"download/") {
		return "", errors.New("下载链接不属于本项目，已忽略")
	}
	if len(releaseMirrorPrefixes) == 0 {
		return "", errors.New("未配置可用镜像源")
	}
	probeCtx, cancel := context.WithTimeout(ctx, releaseMirrorProbeTimeout)
	defer cancel()

	type probeResult struct {
		url string
		err error
	}
	results := make(chan probeResult, len(releaseMirrorPrefixes))
	for _, mirror := range releaseMirrorPrefixes {
		candidate := strings.TrimRight(mirror, "/") + "/" + directURL
		go func(target string) {
			err := engine.probeReleaseMirror(probeCtx, target)
			results <- probeResult{url: target, err: err}
		}(candidate)
	}

	var lastErr error
	for range releaseMirrorPrefixes {
		result := <-results
		if result.err == nil {
			cancel()
			return result.url, nil
		}
		lastErr = result.err
	}
	if lastErr != nil {
		return "", fmt.Errorf("镜像测速失败：%w", lastErr)
	}
	return "", errors.New("所有镜像源均不可用")
}

func (engine *nativeEngine) probeReleaseMirror(ctx context.Context, target string) error {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return err
	}
	request.Header.Set("Range", "bytes=0-0")
	response, err := engine.downloader.client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusPartialContent && response.StatusCode != http.StatusOK {
		return fmt.Errorf("HTTP %d", response.StatusCode)
	}
	contentType := strings.ToLower(strings.TrimSpace(response.Header.Get("Content-Type")))
	if strings.HasPrefix(contentType, "text/html") {
		return errors.New("返回了网页而非安装包")
	}
	return nil
}

func (engine *nativeEngine) fetchLatest(ctx context.Context, server string) (nativeUpdate, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, server+"/v1/latest", nil)
	if err != nil {
		return nativeUpdate{}, err
	}
	response, err := engine.downloader.client.Do(request)
	if err != nil {
		return nativeUpdate{}, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return nativeUpdate{}, fmt.Errorf("检查更新失败：HTTP %d", response.StatusCode)
	}
	var latest nativeUpdate
	return latest, json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(&latest)
}

func (engine *nativeEngine) reportTelemetry(ctx context.Context, payload map[string]any) error {
	servers := nativeUpdateServers()
	if len(servers) == 0 {
		return nil
	}
	body := make(map[string]any, len(payload)+1)
	for key, value := range payload {
		body[key] = value
	}
	if existing, ok := body["installId"].(string); !ok || strings.TrimSpace(existing) == "" {
		if id, err := engine.installID(); err == nil && id != "" {
			body["installId"] = id
		}
	}
	encoded, err := json.Marshal(body)
	if err != nil {
		return err
	}
	reportCtx, cancel := context.WithTimeout(ctx, telemetryReportTimeout)
	defer cancel()
	var lastErr error
	for _, server := range servers {
		if lastErr = engine.postTelemetry(reportCtx, server, encoded); lastErr == nil || reportCtx.Err() != nil {
			break
		}
	}
	return lastErr
}

func (engine *nativeEngine) postTelemetry(ctx context.Context, server string, payload []byte) error {
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, server+"/v1/telemetry", bytes.NewReader(payload))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/json; charset=utf-8")
	response, err := engine.downloader.client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, 4096))
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return fmt.Errorf("遥测上报失败：HTTP %d", response.StatusCode)
	}
	return nil
}

func (engine *nativeEngine) fetchAnnouncement(ctx context.Context) (nativeAnnouncement, error) {
	servers := nativeUpdateServers()
	if len(servers) == 0 {
		return nativeAnnouncement{}, nil
	}
	fetchCtx, cancel := context.WithTimeout(ctx, announcementFetchTimeout)
	defer cancel()
	var announcement nativeAnnouncement
	var err error
	for _, server := range servers {
		if announcement, err = engine.getAnnouncement(fetchCtx, server); err == nil || fetchCtx.Err() != nil {
			break
		}
	}
	if err != nil {
		return nativeAnnouncement{}, err
	}
	announcement.ID = strings.TrimSpace(announcement.ID)
	announcement.Title = strings.TrimSpace(announcement.Title)
	announcement.Content = strings.TrimSpace(announcement.Content)
	announcement.LinkURL = strings.TrimSpace(announcement.LinkURL)
	announcement.LinkLabel = strings.TrimSpace(announcement.LinkLabel)
	if !announcement.Active || announcement.ID == "" || announcement.Content == "" {
		return nativeAnnouncement{}, nil
	}
	return announcement, nil
}

func (engine *nativeEngine) getAnnouncement(ctx context.Context, server string) (nativeAnnouncement, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, server+"/v1/announcement", nil)
	if err != nil {
		return nativeAnnouncement{}, err
	}
	response, err := engine.downloader.client.Do(request)
	if err != nil {
		return nativeAnnouncement{}, err
	}
	defer response.Body.Close()
	if response.StatusCode == http.StatusNotFound || response.StatusCode == http.StatusNoContent {
		return nativeAnnouncement{}, nil
	}
	if response.StatusCode != http.StatusOK {
		return nativeAnnouncement{}, fmt.Errorf("获取公告失败：HTTP %d", response.StatusCode)
	}
	var announcement nativeAnnouncement
	return announcement, json.NewDecoder(io.LimitReader(response.Body, 32*1024)).Decode(&announcement)
}
