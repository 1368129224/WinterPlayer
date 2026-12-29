package core

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestInstallIDConcurrentInitialization(t *testing.T) {
	dir := t.TempDir()
	engine := &nativeEngine{directory: dir}

	const workers = 16
	ids := make([]string, workers)
	errs := make([]error, workers)
	start := make(chan struct{})
	var wg sync.WaitGroup
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func(index int) {
			defer wg.Done()
			<-start
			ids[index], errs[index] = engine.installID()
		}(i)
	}
	close(start)
	wg.Wait()

	for i, err := range errs {
		if err != nil {
			t.Fatalf("worker %d returned error: %v", i, err)
		}
		if !nativeInstallIDPattern.MatchString(ids[i]) {
			t.Fatalf("worker %d returned invalid id %q", i, ids[i])
		}
		if ids[i] != ids[0] {
			t.Fatalf("worker %d returned id %q, want %q", i, ids[i], ids[0])
		}
	}

	raw, err := os.ReadFile(filepath.Join(dir, "install-id"))
	if err != nil {
		t.Fatalf("read install-id: %v", err)
	}
	if string(raw) != ids[0] {
		t.Fatalf("disk install-id = %q, want %q", string(raw), ids[0])
	}
}

func TestNativeReleaseDownloadURL(t *testing.T) {
	originalProject := nativeProjectURL
	t.Cleanup(func() { nativeProjectURL = originalProject })
	nativeProjectURL = "https://github.com/1368129224/WinterPlayer"

	cases := []struct {
		goos, goarch string
		portable     bool
		want         string
	}{
		{"android", "arm64", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-arm64-v8a.apk"},
		{"android", "arm", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-armeabi-v7a.apk"},
		{"android", "amd64", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-x86_64.apk"},
		{"windows", "amd64", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-windows-x64-setup.exe"},
		{"windows", "amd64", true, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-windows-x64.zip"},
		{"darwin", "arm64", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-macos-universal.dmg"},
		{"ios", "arm64", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-ios-unsigned.ipa"},
		{"linux", "amd64", false, "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-linux-x86_64.AppImage"},
		{"linux", "arm64", false, ""},
	}
	releaseURL := "https://github.com/1368129224/WinterPlayer/releases/tag/app-v2.0.7-120"
	for _, tc := range cases {
		got := nativeReleaseDownloadURL("2.0.7+120", releaseURL, tc.goos, tc.goarch, tc.portable)
		if got != tc.want {
			t.Fatalf("nativeReleaseDownloadURL(%s/%s, portable=%v) = %q, want %q", tc.goos, tc.goarch, tc.portable, got, tc.want)
		}
	}
}

func TestResolveUpdateDownloadSelectsHealthyMirror(t *testing.T) {
	originalProject := nativeProjectURL
	originalMirrors := releaseMirrorPrefixes
	t.Cleanup(func() {
		nativeProjectURL = originalProject
		releaseMirrorPrefixes = originalMirrors
	})
	nativeProjectURL = "https://github.com/1368129224/WinterPlayer"

	htmlMirror := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("<html>blocked</html>"))
	}))
	defer htmlMirror.Close()

	slowMirror := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-r.Context().Done():
			return
		case <-time.After(300 * time.Millisecond):
		}
		w.Header().Set("Content-Type", "application/octet-stream")
		w.WriteHeader(http.StatusPartialContent)
	}))
	defer slowMirror.Close()

	fastMirror := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Range") != "bytes=0-0" {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		w.Header().Set("Content-Type", "application/vnd.android.package-archive")
		w.WriteHeader(http.StatusPartialContent)
		_, _ = w.Write([]byte("P"))
	}))
	defer fastMirror.Close()

	releaseMirrorPrefixes = []string{htmlMirror.URL + "/", slowMirror.URL + "/", fastMirror.URL + "/"}
	engine := &nativeEngine{downloader: &Downloader{client: fastMirror.Client()}}
	direct := "https://github.com/1368129224/WinterPlayer/releases/download/app-v2.0.7-120/winterplayer-2.0.7%2B120-arm64-v8a.apk"

	resolved, err := engine.resolveUpdateDownload(context.Background(), direct)
	if err != nil {
		t.Fatalf("resolveUpdateDownload failed: %v", err)
	}
	want := fastMirror.URL + "/" + direct
	if resolved != want {
		t.Fatalf("resolved = %q, want %q", resolved, want)
	}
}

func TestResolveUpdateDownloadRejectsForeignURL(t *testing.T) {
	originalProject := nativeProjectURL
	t.Cleanup(func() { nativeProjectURL = originalProject })
	nativeProjectURL = "https://github.com/1368129224/WinterPlayer"

	engine := &nativeEngine{downloader: &Downloader{client: http.DefaultClient}}
	_, err := engine.resolveUpdateDownload(context.Background(), "https://evil.example/releases/download/a/b.apk")
	if err == nil || !strings.Contains(err.Error(), "不属于本项目") {
		t.Fatalf("expected foreign URL rejection, got: %v", err)
	}
}

func TestCheckUpdateUsesServerAddressWithoutProjectURL(t *testing.T) {
	originalProject := nativeProjectURL
	originalServer := nativeUpdateServer
	t.Cleanup(func() {
		nativeProjectURL = originalProject
		nativeUpdateServer = originalServer
	})
	nativeProjectURL = ""

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/latest" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"version":"2.0.8+120","url":"https://dl.example/winterplayer-2.0.8.apk"}`))
	}))
	defer server.Close()
	nativeUpdateServer = server.URL

	engine := &nativeEngine{downloader: &Downloader{client: server.Client()}}
	update, err := engine.checkUpdate(context.Background(), "2.0.7+119")
	if err != nil {
		t.Fatalf("checkUpdate failed: %v", err)
	}
	if !update.Available || update.Version != "2.0.8+120" || update.URL != "https://dl.example/winterplayer-2.0.8.apk" {
		t.Fatalf("update = %+v", update)
	}
	if update.DownloadURL != "" {
		t.Fatalf("downloadURL = %q, want empty", update.DownloadURL)
	}
	resolved, err := engine.resolveUpdateDownload(context.Background(), update.URL)
	if err != nil || resolved != update.URL {
		t.Fatalf("resolveUpdateDownload = %q, %v", resolved, err)
	}
}

func TestCheckUpdateAcceptsCustomDownloadURLWithoutProjectURL(t *testing.T) {
	originalProject := nativeProjectURL
	originalServer := nativeUpdateServer
	t.Cleanup(func() {
		nativeProjectURL = originalProject
		nativeUpdateServer = originalServer
	})
	nativeProjectURL = ""

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"version":"2.0.8+120","url":"","downloadUrl":"https://dl.example/winterplayer-2.0.8.apk"}`))
	}))
	defer server.Close()
	nativeUpdateServer = server.URL

	engine := &nativeEngine{downloader: &Downloader{client: server.Client()}}
	update, err := engine.checkUpdate(context.Background(), "2.0.7+119")
	if err != nil {
		t.Fatalf("checkUpdate failed: %v", err)
	}
	if update.URL != "https://dl.example/winterplayer-2.0.8.apk" || update.DownloadURL != "https://dl.example/winterplayer-2.0.8.apk" {
		t.Fatalf("update = %+v", update)
	}
}

func TestReportTelemetryPostsPayloadWithInstallID(t *testing.T) {
	originalServer := nativeUpdateServer
	t.Cleanup(func() { nativeUpdateServer = originalServer })

	var receivedPath, receivedMethod string
	var receivedBody map[string]any
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		receivedPath = r.URL.Path
		receivedMethod = r.Method
		if err := json.NewDecoder(r.Body).Decode(&receivedBody); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	defer server.Close()
	nativeUpdateServer = server.URL

	engine := &nativeEngine{
		directory:  t.TempDir(),
		downloader: &Downloader{client: server.Client()},
	}
	err := engine.reportTelemetry(context.Background(), map[string]any{
		"androidId":  "deadbeef00112233",
		"model":      "M2007J1SC",
		"appVersion": "2.0.7+119",
	})
	if err != nil {
		t.Fatalf("reportTelemetry failed: %v", err)
	}
	if receivedMethod != http.MethodPost || receivedPath != "/v1/telemetry" {
		t.Fatalf("got %s %s, want POST /v1/telemetry", receivedMethod, receivedPath)
	}
	if receivedBody["androidId"] != "deadbeef00112233" || receivedBody["model"] != "M2007J1SC" {
		t.Fatalf("unexpected body: %+v", receivedBody)
	}
	installID, _ := receivedBody["installId"].(string)
	if !nativeInstallIDPattern.MatchString(installID) {
		t.Fatalf("expected valid 32-hex installId, got %q", installID)
	}
}

func TestFetchAnnouncementActiveInactiveAndNotFound(t *testing.T) {
	originalServer := nativeUpdateServer
	t.Cleanup(func() { nativeUpdateServer = originalServer })

	status := http.StatusOK
	body := `{"active":true,"id":"ann-1","title":"维护通知","content":"今晚维护 10 分钟","linkUrl":"https://example.test/news","linkLabel":"详情","showOnce":true,"blocking":false}`
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/announcement" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	defer server.Close()
	nativeUpdateServer = server.URL

	engine := &nativeEngine{downloader: &Downloader{client: server.Client()}}
	got, err := engine.fetchAnnouncement(context.Background())
	if err != nil {
		t.Fatalf("fetchAnnouncement failed: %v", err)
	}
	if !got.Active || got.ID != "ann-1" || got.Title != "维护通知" || got.Content != "今晚维护 10 分钟" || !got.ShowOnce || got.Blocking {
		t.Fatalf("unexpected announcement: %+v", got)
	}

	body = `{"active":false}`
	got, err = engine.fetchAnnouncement(context.Background())
	if err != nil || got.Active {
		t.Fatalf("expected inactive announcement, got %+v, err=%v", got, err)
	}

	status = http.StatusNotFound
	body = ""
	got, err = engine.fetchAnnouncement(context.Background())
	if err != nil || got.Active {
		t.Fatalf("expected 404 to degrade to empty announcement, got %+v, err=%v", got, err)
	}
}
