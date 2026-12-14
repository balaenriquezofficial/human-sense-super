package com.local.humansense;

import android.app.Presentation;
import android.content.Context;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Display;
import android.view.WindowManager;
import android.webkit.WebView;

/** The see-through HUD shown on display glasses (RayNeo etc.). Black = clear in the glasses. */
public class HudPresentation extends Presentation {
    private final Object bridge;
    private WebView web;

    public HudPresentation(Context outer, Display display, Object bridge) {
        super(outer, display);
        this.bridge = bridge;
    }

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        // never take the controller or touch away from the handheld screen
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                | WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        web = MainActivity.hudWebView(getContext(), bridge, "");
        setContentView(web);
    }

    @Override protected void onStop() {
        if (web != null) { web.destroy(); web = null; }
        super.onStop();
    }

    static WebView make(Context c) { WebView w = new WebView(c); w.setBackgroundColor(Color.BLACK); return w; }
}
