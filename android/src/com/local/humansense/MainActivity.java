package com.local.humansense;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.content.Context;
import android.content.IntentFilter;
import android.hardware.display.DisplayManager;
import android.os.BatteryManager;
import android.os.Handler;
import android.os.Looper;
import android.view.Display;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.content.pm.ResolveInfo;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;

import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {
    private WebView web;
    private FrameLayout root;
    private Bridge bridge;
    private DisplayManager dm;
    private HudPresentation hud;            // HUD on the glasses
    private WebView hudOverlay;             // HUD on the handheld (preview, or when the glasses can't take a second picture)
    private boolean resumed, previewing, overlayFallback;
    private final Handler ui = new Handler(Looper.getMainLooper());

    static WebView hudWebView(Context c, Object bridge, String hash) {
        WebView w = HudPresentation.make(c);
        WebSettings s = w.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        w.addJavascriptInterface(bridge, "HumanSenseNative");
        w.setFocusable(false);
        w.loadUrl("file:///android_asset/hud.html" + hash);
        return w;
    }

    private boolean hudEnabled() { return getSharedPreferences("hs", MODE_PRIVATE).getBoolean("hud", true); }

    /** An external screen that isn't the handheld's own: display glasses over USB-C. */
    private Display glasses() {
        if (dm == null) return null;
        Display[] ds = dm.getDisplays(DisplayManager.DISPLAY_CATEGORY_PRESENTATION);
        for (Display d : ds) if (d.getDisplayId() != Display.DEFAULT_DISPLAY && d.isValid()) return d;
        return null;
    }

    /** Shows the HUD on the glasses while the app is open; back to normal when they're unplugged. */
    private void refreshHud() {
        Display g = resumed && hudEnabled() ? glasses() : null;
        if (hud != null && (g == null || hud.getDisplay().getDisplayId() != g.getDisplayId())) {
            try { hud.dismiss(); } catch (Exception ignored) { }
            hud = null;
        }
        overlayFallback = false;
        if (g != null && hud == null) {
            try {
                hud = new HudPresentation(this, g, bridge);
                hud.show();
            } catch (Exception e) {             // the glasses only mirror: show the HUD on the main screen instead
                hud = null;
                overlayFallback = true;
            }
        }
        showOverlay(previewing || overlayFallback);
        web.evaluateJavascript("window.hsGlasses && hsGlasses(" + (hud != null || overlayFallback) + ")", null);
    }

    private void showOverlay(boolean on) {
        if (on && hudOverlay == null) {
            hudOverlay = hudWebView(this, bridge, previewing ? "#preview" : "");
            root.addView(hudOverlay, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        } else if (!on && hudOverlay != null) {
            root.removeView(hudOverlay);
            hudOverlay.destroy();
            hudOverlay = null;
        }
    }

    private final DisplayManager.DisplayListener displays = new DisplayManager.DisplayListener() {
        @Override public void onDisplayAdded(int id) { ui.postDelayed(MainActivity.this::refreshHud, 400); }
        @Override public void onDisplayRemoved(int id) { refreshHud(); }
        @Override public void onDisplayChanged(int id) { }
    };

    @Override protected void onResume() { super.onResume(); resumed = true; refreshHud(); }
    @Override protected void onPause() { resumed = false; refreshHud(); super.onPause(); }
    @Override protected void onDestroy() { if (dm != null) dm.unregisterDisplayListener(displays); super.onDestroy(); }

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().setStatusBarColor(Color.BLACK);
        getWindow().setNavigationBarColor(Color.BLACK);
        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        bridge = new Bridge();
        web.addJavascriptInterface(bridge, "HumanSenseNative");
        web.loadUrl("file:///android_asset/index.html");
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);
        dm = getSystemService(DisplayManager.class);
        dm.registerDisplayListener(displays, ui);
        web.setFocusable(true);
        web.requestFocus();
        askPermissions();
    }

    /** Handhelds: hide the status/navigation bars, swipe from an edge to show them. */
    @Override public void onWindowFocusChanged(boolean has) {
        super.onWindowFocusChanged(has);
        if (has && Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                c.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        }
    }

    /** Controller buttons -> keys the page understands (A = Enter, B/back = close, X = camera, Y = Bluetooth,
     *  Start = settings, Select = log, L1/R1 = previous/next item). */
    @Override public boolean dispatchKeyEvent(KeyEvent e) {
        String key = null;
        switch (e.getKeyCode()) {
            case KeyEvent.KEYCODE_BUTTON_A: case KeyEvent.KEYCODE_DPAD_CENTER: key = "Enter"; break;
            case KeyEvent.KEYCODE_BUTTON_B: case KeyEvent.KEYCODE_BACK: case KeyEvent.KEYCODE_ESCAPE: key = "Back"; break;
            case KeyEvent.KEYCODE_BUTTON_X: key = "PadX"; break;
            case KeyEvent.KEYCODE_BUTTON_Y: key = "PadY"; break;
            case KeyEvent.KEYCODE_BUTTON_START: key = "PadStart"; break;
            case KeyEvent.KEYCODE_BUTTON_SELECT: key = "PadSelect"; break;
            case KeyEvent.KEYCODE_BUTTON_L1: key = "PadL1"; break;
            case KeyEvent.KEYCODE_BUTTON_R1: key = "PadR1"; break;
            case KeyEvent.KEYCODE_DPAD_UP: key = "ArrowUp"; break;
            case KeyEvent.KEYCODE_DPAD_DOWN: key = "ArrowDown"; break;
            case KeyEvent.KEYCODE_DPAD_LEFT: key = "ArrowLeft"; break;
            case KeyEvent.KEYCODE_DPAD_RIGHT: key = "ArrowRight"; break;
        }
        if (key == null) return super.dispatchKeyEvent(e);
        if (e.getAction() == KeyEvent.ACTION_DOWN && "Back".equals(key) && previewing) {
            previewing = false; showOverlay(overlayFallback); return true;
        }
        if (e.getAction() == KeyEvent.ACTION_DOWN) {
            final String k = key;
            web.evaluateJavascript("window.hsPad ? hsPad('" + k + "') : false", v -> {
                // the page answers false when Back had nothing to close: minimize, so sensing keeps going
                if ("Back".equals(k) && !"true".equals(v)) moveTaskToBack(true);
            });
        }
        return true;
    }

    private Intent fpvIntent() {
        PackageManager pm = getPackageManager();
        for (String pkg : new String[]{"com.fpvdroid.app", "com.fpvdroid"}) {
            Intent i = pm.getLaunchIntentForPackage(pkg);
            if (i != null) return i;
        }
        Intent q = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        for (ResolveInfo r : pm.queryIntentActivities(q, 0)) {
            String pkg = r.activityInfo.packageName;
            if (pkg.equals(getPackageName())) continue;
            String label = String.valueOf(r.loadLabel(pm)).toLowerCase();
            if (pkg.toLowerCase().contains("fpvdroid") || label.contains("fpvdroid") || label.contains("fpv droid"))
                return pm.getLaunchIntentForPackage(pkg);
        }
        return null;
    }

    private void askPermissions() {
        List<String> need = new ArrayList<>();
        need.add(Manifest.permission.ACCESS_FINE_LOCATION);
        need.add(Manifest.permission.ACCESS_COARSE_LOCATION);
        if (Build.VERSION.SDK_INT >= 31) {
            need.add(Manifest.permission.BLUETOOTH_SCAN);
            need.add(Manifest.permission.BLUETOOTH_CONNECT);
        }
        if (Build.VERSION.SDK_INT >= 33) need.add(Manifest.permission.POST_NOTIFICATIONS);
        List<String> missing = new ArrayList<>();
        for (String p : need) if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) missing.add(p);
        if (missing.isEmpty()) startSensor();
        else requestPermissions(missing.toArray(new String[0]), 7);
    }

    @Override public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        startSensor();
    }

    private void startSensor() {
        Intent i = new Intent(this, SensorService.class);
        try {
            startForegroundService(i);
        } catch (Exception e) {
            SensorEngine.get(this).start();   // fall back to sensing only while the app is open
        }
    }

    /** Back button minimizes instead of closing, so sensing keeps going. */
    @Override public void onBackPressed() { moveTaskToBack(true); }

    final class Bridge {
        @JavascriptInterface public String snapshot() { return SensorEngine.get(MainActivity.this).snapshot(); }

        @JavascriptInterface public void command(String path) {
            SensorEngine e = SensorEngine.get(MainActivity.this);
            if ("/recal".equals(path)) e.recalibrate();
            else if (path != null && path.startsWith("/sens/")) e.setSens(path.substring(6));
        }

        @JavascriptInterface public String btAll(String detail) {
            return SensorEngine.get(MainActivity.this).btAll(detail == null ? "" : detail);
        }

        @JavascriptInterface public String btTop() { return SensorEngine.get(MainActivity.this).btList(); }

        @JavascriptInterface public int battery() {
            BatteryManager bm = getSystemService(BatteryManager.class);
            return bm == null ? -1 : bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
        }

        /** "on" | "off" for the glasses HUD; "preview" shows it on the handheld until B is pressed. */
        @JavascriptInterface public void hud(String mode) {
            runOnUiThread(() -> {
                if ("preview".equals(mode)) previewing = true;
                else getSharedPreferences("hs", MODE_PRIVATE).edit().putBoolean("hud", "on".equals(mode)).apply();
                refreshHud();
            });
        }

        @JavascriptInterface public String hudState() {
            return (hudEnabled() ? "on" : "off") + (hud != null || overlayFallback ? ",glasses" : "");
        }

        @JavascriptInterface public boolean hasFpv() { return fpvIntent() != null; }

        @JavascriptInterface public boolean openFpv() {
            Intent i = fpvIntent();
            if (i == null) return false;
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            runOnUiThread(() -> startActivity(i));
            return true;
        }

        @JavascriptInterface public void vibrate() {
            Vibrator v = getSystemService(Vibrator.class);
            if (v != null) v.vibrate(VibrationEffect.createWaveform(new long[]{0, 120, 80, 220}, -1));
        }
    }
}
