package dev.chimera.lab.webview;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import java.io.ByteArrayInputStream;

/**
 * Minimal Android test surface. Run only with the loopback fixture and a
 * per-run ticket. No native JavaScript bridge, storage access or DevTools.
 */
public final class ChimeraTouchLab extends Activity {
    private WebView web;
    private int port;
    private String ticket;
    private GestureProbe probe;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        port = getIntent().getIntExtra("port", 0);
        ticket = getIntent().getStringExtra("ticket");
        if (port < 1024 || port > 65535 || ticket == null || !ticket.matches("[a-f0-9]{32}")) {
            finish();
            return;
        }
        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(7, 9, 14));
        WebSettings options = web.getSettings();
        options.setAllowFileAccess(false);
        options.setAllowContentAccess(false);
        options.setJavaScriptEnabled(true);
        options.setDomStorageEnabled(true);
        options.setUseWideViewPort(true);
        options.setMediaPlaybackRequiresUserGesture(true);
        options.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                // Only the native call below can navigate the test WebView.
                return true;
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                if ("http".equals(url.getScheme()) && "127.0.0.1".equals(url.getHost())
                        && port == url.getPort() && url.getUserInfo() == null) {
                    return null;
                }
                return new WebResourceResponse("text/plain", "utf-8",
                        new ByteArrayInputStream(new byte[0]));
            }
        });
        // Edge-to-edge activities can receive an IME inset even when the
        // WebView still reports the whole screen as its visual viewport.
        // Resize the host once, using the real inset instead of a guessed
        // keyboard height. Older Android versions still use adjustResize.
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            FrameLayout container = new FrameLayout(this);
            container.addView(web);
            container.setOnApplyWindowInsetsListener((view, insets) -> {
                int bottom = insets.getInsets(WindowInsets.Type.ime()).bottom;
                if (view.getPaddingBottom() != bottom) {
                    view.setPadding(0, 0, 0, bottom);
                }
                return WindowInsets.CONSUMED;
            });
            setContentView(container);
            container.requestApplyInsets();
        } else {
            setContentView(web);
        }
        rotate(getIntent());
        web.loadUrl("http://127.0.0.1:" + port + "/remote?tab=live&video=lab&peer=fixture&ticket=" + ticket);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (web == null || !ticket.equals(intent.getStringExtra("ticket"))
                || port != intent.getIntExtra("port", 0)) {
            finish();
            return;
        }
        if (intent.hasExtra("gesture")) {
            if (getPackageName().equals("dev.chimera.lab.gestures") &&
                    (probe == null || !probe.busy())) {
                probe = GestureProbe.start(web, intent);
            }
            return;
        }
        if (probe != null) probe.stop();
        rotate(intent);
    }

    private void rotate(Intent intent) {
        boolean wide = intent.getBooleanExtra("wide", false);
        setRequestedOrientation(wide ? ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                                     : ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);
    }

    @Override
    public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        if (!focus || web == null) return;
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController bars = getWindow().getInsetsController();
            if (bars != null) {
                bars.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                bars.hide(WindowInsets.Type.systemBars());
            }
        } else {
            web.setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                    | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION);
        }
    }

    @Override
    protected void onDestroy() {
        if (probe != null) probe.stop();
        if (web != null) {
            web.stopLoading();
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
