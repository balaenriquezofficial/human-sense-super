package com.local.humansense;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.content.Context;
import android.net.wifi.SupplicantState;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.util.SparseArray;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Phone version of the Human Sense sensor.
 * WiFi: watches how the connected router's signal strength wobbles (Android
 * only refreshes it every second or few, so this is coarser than on a PC).
 * Bluetooth: counts nearby phones / watches / earbuds for a people guess.
 */
public final class SensorEngine {
    private static SensorEngine instance;

    public static synchronized SensorEngine get(Context ctx) {
        if (instance == null) instance = new SensorEngine(ctx.getApplicationContext());
        return instance;
    }

    static final int HZ = 10;
    static final int WINDOW = 8 * HZ;            // 8 s of samples per motion estimate
    static final int CAL_SECONDS = 20;
    static final long HOLD_MS = 3000;
    static final int BT_ON_MS = 8000, BT_OFF_MS = 12000, BT_KEEP_MS = 30000, BT_MIN_RSSI = -88;

    private final Context ctx;
    private final WifiManager wifi;
    private HandlerThread thread;
    private Handler h;
    private boolean running;

    // wifi motion
    private final ArrayDeque<Integer> win = new ArrayDeque<>();
    private final ArrayDeque<Float> history = new ArrayDeque<>();
    private final ArrayDeque<Float> emaHist = new ArrayDeque<>();
    private final ArrayDeque<float[]> waterfall = new ArrayDeque<>();
    private final List<Float> calScores = new ArrayList<>();
    private float ema, floor, spread, threshold = -1, calMean, p95;
    private boolean calibrating, presence, linked;
    private long calStart, lastMotion;
    private int events, lastRssi;
    private String sens = "med";

    // bluetooth
    private BluetoothLeScanner scanner;
    private boolean scanning;
    private final Map<String, Dev> devs = new HashMap<>();
    private Set<String> bonded = new HashSet<>();
    private boolean btOk;

    private static final class Dev {
        String kind, maker, defCat, defLabel, defConf, addr, name = "";
        int rssi, txp = Integer.MIN_VALUE; long t, first; boolean paired;
        List<Integer> mfr = new ArrayList<>(); List<String> uuids = new ArrayList<>();
        final ArrayDeque<long[]> hist = new ArrayDeque<>();   // {elapsed ms, rssi}
    }
    /** The Bluetooth table/finder is open: scan without the usual pauses until this time. */
    private volatile long findUntil;

    private SensorEngine(Context ctx) {
        this.ctx = ctx;
        this.wifi = (WifiManager) ctx.getSystemService(Context.WIFI_SERVICE);
    }

    public synchronized void start() {
        if (running) return;
        running = true;
        thread = new HandlerThread("humansense");
        thread.start();
        h = new Handler(thread.getLooper());
        recalibrate();
        h.post(sampleTask);
        h.post(btStart);
    }

    public synchronized void stop() {
        running = false;
        if (h != null) {
            h.removeCallbacksAndMessages(null);
            h.post(this::stopScan);
        }
        if (thread != null) thread.quitSafely();
    }

    public synchronized void recalibrate() {
        calStart = SystemClock.elapsedRealtime();
        calScores.clear();
        calibrating = true;
        presence = false;
        threshold = -1;
        history.clear();
    }

    public synchronized void setSens(String s) {
        if (!s.equals("low") && !s.equals("med") && !s.equals("high") && !s.equals("max")) return;
        sens = s;
        if (!calibrating) setThreshold();
    }

    private float k() {
        switch (sens) {
            case "low": return 6f;
            case "high": return 2.5f;
            case "max": return 1.6f;
            default: return 4f;
        }
    }

    private void setThreshold() {
        float mul = sens.equals("low") ? 1.6f : sens.equals("high") ? 1.05f : sens.equals("max") ? 0.85f : 1.25f;
        threshold = Math.max(Math.max(floor + Math.max(Math.max(k() * spread, 0.15f * floor), 0.5f), p95 * mul), 0.6f);
    }

    // ---------------- WiFi sampling ----------------
    private final Runnable sampleTask = new Runnable() {
        @Override public void run() {
            if (!running) return;
            sample();
            h.postDelayed(this, 1000 / HZ);
        }
    };

    @SuppressWarnings("deprecation")
    private synchronized void sample() {
        long now = SystemClock.elapsedRealtime();
        WifiInfo info = null;
        try { info = wifi.getConnectionInfo(); } catch (Exception ignored) { }
        linked = info != null && info.getSupplicantState() == SupplicantState.COMPLETED && info.getRssi() > -127;
        if (!linked) return;
        int rssi = info.getRssi();
        lastRssi = rssi;
        win.addLast(rssi);
        while (win.size() > WINDOW) win.removeFirst();
        if (win.size() >= WINDOW / 4) {
            float mean = 0;
            for (int v : win) mean += v;
            mean /= win.size();
            float var = 0, jumps = 0;
            Integer prev = null;
            for (int v : win) {
                var += (v - mean) * (v - mean);
                if (prev != null) jumps += Math.abs(v - prev);
                prev = v;
            }
            float raw = (float) Math.sqrt(var / win.size()) + jumps * HZ / win.size();
            ema = 0.2f * raw + 0.8f * ema;
        }
        if (calibrating) {
            calScores.add(ema);
            if (now - calStart >= CAL_SECONDS * 1000L) finishCal();
        } else {
            if (ema > threshold) {
                if (!presence) events++;
                presence = true;
                lastMotion = now;
            } else if (presence && now - lastMotion > HOLD_MS) {
                presence = false;
            }
        }
        push(history, ema, 30 * HZ);
        push(emaHist, ema, 3 * HZ);
        waterfall.addLast(new float[]{calibrating ? 0 : rssi - calMean});
        while (waterfall.size() > 120) waterfall.removeFirst();
    }

    private static void push(ArrayDeque<Float> q, float v, int max) {
        q.addLast(v);
        while (q.size() > max) q.removeFirst();
    }

    private void finishCal() {
        List<Float> s = new ArrayList<>(calScores);
        if (s.isEmpty()) s.add(0f);
        Collections.sort(s);
        floor = s.get(s.size() / 2);
        List<Float> dev = new ArrayList<>();
        for (float x : s) dev.add(Math.abs(x - floor));
        Collections.sort(dev);
        spread = Math.max(dev.get(dev.size() / 2) * 1.4826f, 0.05f);
        p95 = s.get(Math.min(s.size() - 1, (int) (0.95 * s.size())));
        float m = 0;
        for (int v : win) m += v;
        calMean = win.isEmpty() ? lastRssi : m / win.size();
        calibrating = false;
        setThreshold();
    }

    // ---------------- Bluetooth ----------------
    private final Runnable btStart = new Runnable() {
        @Override public void run() {
            if (!running) return;
            startScan();
            h.postDelayed(btStop, BT_ON_MS);
        }
    };
    private final Runnable btStop = new Runnable() {
        @Override public void run() {
            if (running && SystemClock.elapsedRealtime() < findUntil) { h.postDelayed(btStop, 1000); return; }
            stopScan();
            if (running) h.postDelayed(btStart, BT_OFF_MS);
        }
    };

    private void startScan() {
        try {
            BluetoothManager bm = (BluetoothManager) ctx.getSystemService(Context.BLUETOOTH_SERVICE);
            BluetoothAdapter ad = bm == null ? null : bm.getAdapter();
            if (ad == null || !ad.isEnabled()) { btOk = false; return; }
            Set<String> b = new HashSet<>();
            for (BluetoothDevice d : ad.getBondedDevices()) b.add(d.getAddress());
            bonded = b;
            scanner = ad.getBluetoothLeScanner();
            if (scanner == null) { btOk = false; return; }
            ScanSettings st = new ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build();
            scanner.startScan(null, st, scanCb);
            scanning = true;
            btOk = true;
        } catch (SecurityException e) {
            btOk = false;
        }
    }

    private void stopScan() {
        try {
            if (scanner != null && scanning) scanner.stopScan(scanCb);
        } catch (Exception ignored) { }
        scanning = false;
    }

    private final ScanCallback scanCb = new ScanCallback() {
        @Override public void onScanResult(int type, ScanResult r) { onDevice(r); }
        @Override public void onBatchScanResults(List<ScanResult> rs) { for (ScanResult r : rs) onDevice(r); }
    };

    private synchronized void onDevice(ScanResult r) {
        String addr = r.getDevice().getAddress();
        ScanRecord rec = r.getScanRecord();
        String name = rec != null && rec.getDeviceName() != null ? rec.getDeviceName() : "";
        List<Integer> mfr = new ArrayList<>();
        if (rec != null) {
            SparseArray<byte[]> md = rec.getManufacturerSpecificData();
            if (md != null) for (int i = 0; i < md.size(); i++) mfr.add(md.keyAt(i));
        }
        List<String> uuids = new ArrayList<>();
        if (rec != null && rec.getServiceUuids() != null)
            for (android.os.ParcelUuid u : rec.getServiceUuids()) {
                String us = u.toString();
                if (us.length() >= 8) uuids.add(us.substring(4, 8).toLowerCase(Locale.ROOT));
            }
        String[] km = Classify.of(name, mfr);
        String[] def = Classify.defense(name, uuids);
        Dev d = devs.get(addr);
        long nowt = SystemClock.elapsedRealtime();
        if (d == null) { d = new Dev(); d.first = nowt; }
        d.kind = km[0]; d.maker = km[1];
        d.defCat = def[0]; d.defLabel = def[1]; d.defConf = def[2];
        d.rssi = r.getRssi(); d.t = nowt;
        d.addr = addr; d.paired = bonded.contains(addr);
        if (!name.isEmpty()) d.name = name;
        d.mfr = mfr; d.uuids = uuids;
        if (rec != null && rec.getTxPowerLevel() != Integer.MIN_VALUE) d.txp = rec.getTxPowerLevel();
        if (d.hist.isEmpty() || d.hist.peekLast()[0] < nowt - 200) d.hist.addLast(new long[]{nowt, d.rssi});
        while (d.hist.size() > 240) d.hist.removeFirst();
        devs.put(addr, d);
    }

    private JSONObject btSnapshot() throws JSONException {
        long now = SystemClock.elapsedRealtime();
        int p = 0, w = 0, o = 0;
        List<Dev> items = new ArrayList<>();
        Iterator<Map.Entry<String, Dev>> it = devs.entrySet().iterator();
        while (it.hasNext()) {
            Dev d = it.next().getValue();
            if (now - d.t > BT_KEEP_MS) { it.remove(); continue; }
            if (d.paired || d.rssi < BT_MIN_RSSI || d.kind.equals("fixed")) continue;
            if (d.kind.equals("phone")) p++;
            else if (d.kind.equals("wearable")) w++;
            else o++;
            items.add(d);
        }
        int low = p > 0 ? p : (w > 0 ? 1 : 0);
        int guess = Math.max(low, Math.round(p + w * 0.35f + o * 0.15f));
        int high = Math.max(p + w + o / 3, guess);
        JSONObject bt = new JSONObject();
        bt.put("ok", btOk);
        bt.put("people", guess);
        bt.put("low", low);
        bt.put("high", high);
        bt.put("phones", p);
        bt.put("wearables", w);
        bt.put("other", o);
        return bt;
    }

    private JSONObject defenseSnapshot() throws JSONException {
        long now = SystemClock.elapsedRealtime();
        JSONArray trackers = new JSONArray(), cameras = new JSONArray(), following = new JSONArray();
        for (Dev d : devs.values()) {
            if (d.defCat == null || d.paired) continue;
            long seen = now - d.first;
            JSONObject it = new JSONObject();
            it.put("label", d.defLabel); it.put("conf", d.defConf); it.put("rssi", d.rssi);
            it.put("mins", Math.round(seen / 6000.0) / 10.0); it.put("name", d.maker == null ? "" : "");
            if (d.defCat.equals("tracker")) {
                trackers.put(it);
                if (seen > 180000 && d.rssi > -80) following.put(it);
            } else cameras.put(it);
        }
        JSONObject dv = new JSONObject();
        dv.put("ok", true);
        dv.put("trackers", trackers); dv.put("cameras", cameras); dv.put("following", following);
        dv.put("wifi_jam", "ok");            // Android can't read beacon-loss stats
        dv.put("ble_flood", false);
        dv.put("new_count", 0);
        dv.put("note", trackers.length() + " tracker(s), " + cameras.length() + " camera(s)");
        return dv;
    }

    // ---------------- Bluetooth table + finder (same math as the desktop app) ----------------
    static final Map<String, String> UUID_NAMES = new HashMap<>();
    static final Map<Integer, String> MAKERS = new HashMap<>();
    static {
        String[] u = {"180d", "Heart rate", "180f", "Battery", "180a", "Device info", "1812", "HID (keyboard/mouse/pad)",
            "fe9f", "Google services", "fe2c", "Google Fast Pair", "fd6f", "Exposure notification", "feaa", "Eddystone beacon",
            "fd44", "Apple Find My", "feed", "Tile", "feec", "Tile", "fd84", "Tile", "fd5a", "Samsung SmartTag",
            "fe33", "Chipolo", "fe07", "Sonos", "fd82", "Sony", "fe03", "Amazon", "fcf1", "Google Find Hub network",
            "feb9", "LG", "1800", "Generic access", "1801", "Generic attribute"};
        for (int i = 0; i < u.length; i += 2) UUID_NAMES.put(u[i], u[i + 1]);
        Object[] m = {76, "Apple", 117, "Samsung", 224, "Google", 6, "Microsoft", 911, "Xiaomi", 637, "Huawei",
            1255, "OnePlus", 135, "Garmin", 343, "Amazfit", 0x0171, "Amazon", 0x0310, "Fitbit", 89, "Nordic",
            301, "Sony", 0x0157, "Anhui Huami", 0x038f, "Xiaomi", 0x0499, "Ruuvi", 0x02e5, "Espressif", 0x05a7, "Sonos",
            0x0059, "Nordic", 0x000a, "Qualcomm", 0x001d, "Qualcomm", 0x0075, "Samsung", 0x0087, "Garmin"};
        for (int i = 0; i < m.length; i += 2) MAKERS.put((Integer) m[i], (String) m[i + 1]);
    }

    /** Keeps the scan running (finder or table open). */
    public void keepScanning() {
        findUntil = SystemClock.elapsedRealtime() + 8000;
        if (h != null) h.post(() -> {
            if (running && !scanning) { h.removeCallbacks(btStart); h.removeCallbacks(btStop); startScan(); h.postDelayed(btStop, BT_ON_MS); }
        });
    }

    private static double ft(int p1, int rssi, double n) { return Math.round(Math.pow(10, (p1 - rssi) / (10 * n)) * 3.281 * 10) / 10.0; }

    /** All devices heard, strongest first. detail = address that also gets its signal history. */
    public synchronized String btAll(String detail) {
        keepScanning();
        return btJson(detail);
    }

    /** Same list without forcing non-stop scanning (for the glasses HUD). */
    public synchronized String btList() { return btJson(""); }

    private String btJson(String detail) {
        try {
            long now = SystemClock.elapsedRealtime();
            List<JSONObject> rows = new ArrayList<>();
            for (Dev d : devs.values()) {
                if (d.hist.isEmpty() || now - d.t > 120000) continue;
                List<Integer> recent = new ArrayList<>(); double nw = 0, od = 0; int nn = 0, on = 0;
                for (long[] e : d.hist) {
                    double age = (now - e[0]) / 1000.0;
                    if (age <= 5) recent.add((int) e[1]);
                    if (age <= 4) { nw += e[1]; nn++; } else if (age <= 12) { od += e[1]; on++; }
                }
                if (recent.isEmpty()) recent.add(d.rssi);
                Collections.sort(recent);
                int sig = recent.get(recent.size() / 2);
                int p1 = d.txp >= -40 && d.txp <= 20 ? d.txp - 41 : -59;
                JSONObject o = new JSONObject();
                o.put("addr", d.addr); o.put("name", d.name); o.put("alias", "");
                o.put("kind", d.kind); o.put("icon", "");
                String maker = d.maker == null ? "" : d.maker;
                JSONArray mk = new JSONArray();
                for (int m : d.mfr) { String nm = MAKERS.get(m); mk.put(nm != null ? nm : "Company #" + m); if (maker.isEmpty() && nm != null) maker = nm; }
                o.put("maker", maker); o.put("makers", mk);
                JSONArray sv = new JSONArray();
                for (String uu : d.uuids) { String nm = UUID_NAMES.get(uu); sv.put(nm != null ? nm : "Service 0x" + uu); }
                o.put("services", sv);
                o.put("paired", d.paired); o.put("connected", false); o.put("trusted", d.paired);
                o.put("txpower", d.txp == Integer.MIN_VALUE ? JSONObject.NULL : d.txp);
                o.put("addr_type", "");
                o.put("tracker", "tracker".equals(d.defCat) ? d.defLabel : JSONObject.NULL);
                o.put("camera", "camera".equals(d.defCat));
                o.put("rssi", sig); o.put("raw", d.hist.peekLast()[1]);
                o.put("ft", ft(p1, sig, 2.6)); o.put("ft_lo", ft(p1, sig, 3.3)); o.put("ft_hi", ft(p1, sig, 2.0));
                o.put("trend", nn >= 2 && on >= 2 ? Math.round((nw / nn - od / on) * 10) / 10.0 : 0.0);
                o.put("seen_s", (now - d.first) / 1000);
                o.put("ago_s", Math.round((now - d.t) / 100.0) / 10.0);
                if (d.addr.equals(detail)) {
                    JSONArray hs = new JSONArray();
                    for (long[] e : d.hist) if (now - e[0] <= 60000) hs.put(new JSONArray().put(Math.round((e[0] - now) / 100.0) / 10.0).put(e[1]));
                    o.put("hist", hs);
                }
                rows.add(o);
            }
            Collections.sort(rows, (a, b) -> b.optInt("rssi") - a.optInt("rssi"));
            JSONObject out = new JSONObject();
            JSONArray arr = new JSONArray();
            for (JSONObject o : rows) { arr.put(o); if (o.optString("addr").equals(detail)) out.put("device", o); }
            out.put("devices", arr); out.put("scanning", btOk);
            return out.toString();
        } catch (JSONException e) {
            return "{\"devices\":[]}";
        }
    }

    // ---------------- snapshot for the page ----------------
    public synchronized String snapshot() {
        try {
            long now = SystemClock.elapsedRealtime();
            String state = !linked ? "NO WIFI" : calibrating ? "LEARNING" : presence ? "PRESENCE" : "CLEAR";
            JSONObject o = new JSONObject();
            o.put("state", state);
            o.put("presence", presence && "PRESENCE".equals(state));
            o.put("cal_left", calibrating ? Math.max(0, CAL_SECONDS - (now - calStart) / 1000.0) : 0);
            o.put("cal_total", CAL_SECONDS);
            o.put("now", r2(ema));
            o.put("floor", r2(floor));
            float peak = 0;
            JSONArray hist = new JSONArray();
            for (float v : history) { hist.put(r2(v)); peak = Math.max(peak, v); }
            o.put("history", hist);
            o.put("peak", r2(peak));
            o.put("threshold", threshold > 0 ? r2(threshold) : JSONObject.NULL);
            o.put("margin", threshold > 0 ? r2(threshold - ema) : JSONObject.NULL);
            o.put("signal_dbm", linked ? lastRssi : JSONObject.NULL);
            o.put("replies", -1);
            o.put("iface", "phone");
            o.put("sens", sens);
            o.put("events", events);
            JSONArray wf = new JSONArray();
            for (float[] row : waterfall) wf.put(new JSONArray().put(r2(row[0])));
            o.put("waterfall", wf);
            o.put("lanes", new JSONArray().put("RSSI"));
            o.put("hz", HZ);
            o.put("side", JSONObject.NULL);
            float shadow = 0;
            if (!calibrating && win.size() >= HZ) {
                Integer[] wv = win.toArray(new Integer[0]);
                float m = 0;
                for (int i = wv.length - HZ; i < wv.length; i++) m += wv[i];
                m /= HZ;
                shadow = Math.max(-1f, Math.min(1f, ((calMean - m) - 0.8f) / 1.5f));
            }
            o.put("shadow", r2(shadow));
            float trend = 0;
            if (emaHist.size() >= 2 * HZ) {
                Float[] e = emaHist.toArray(new Float[0]);
                float a = 0, b = 0;
                for (int i = e.length - HZ; i < e.length; i++) a += e[i];
                for (int i = e.length - 2 * HZ; i < e.length - HZ; i++) b += e[i];
                trend = (a - b) / HZ;
            }
            o.put("trend", r2(trend));
            float close = 0;
            if (threshold > 0) {
                float span = Math.max(threshold * 2.2f - floor, 0.1f);
                close = Math.min(1f, Math.max(0f, (ema - floor) / span));
            }
            o.put("closeness", r2(close));
            o.put("bt", btSnapshot());
            JSONArray bl = new JSONArray();     // nearby gadgets for the radar (strongest first)
            List<Dev> near = new ArrayList<>();
            for (Dev d : devs.values()) if (!d.paired && d.rssi >= BT_MIN_RSSI && !"fixed".equals(d.kind) && now - d.t < BT_KEEP_MS) near.add(d);
            Collections.sort(near, (a, b) -> b.rssi - a.rssi);
            for (int i = 0; i < Math.min(12, near.size()); i++) {
                Dev d = near.get(i);
                JSONObject it = new JSONObject();
                it.put("kind", d.kind); it.put("maker", d.maker == null ? "" : d.maker); it.put("rssi", d.rssi);
                it.put("id", d.addr == null ? "" : d.addr.substring(Math.max(0, d.addr.length() - 8))); it.put("name", d.name);
                bl.put(it);
            }
            o.put("bt_list", bl);
            o.put("defense", defenseSnapshot());
            o.put("ver", "android-1");
            o.put("device", android.os.Build.MODEL.toUpperCase(Locale.ROOT));
            return o.toString();
        } catch (JSONException e) {
            return "{}";
        }
    }

    public synchronized String summary() {
        String s = !linked ? "No WiFi" : calibrating ? "Learning the room..." : presence ? "PRESENCE detected" : "Clear";
        try {
            JSONObject bt = btSnapshot();
            return s + " · ~" + bt.getInt("people") + " people nearby";
        } catch (JSONException e) {
            return s;
        }
    }

    public synchronized boolean isPresence() { return presence; }

    private static double r2(float v) { return Math.round(v * 100) / 100.0; }

    static final class Classify {
        static final Map<Integer, String> PHONE = new HashMap<>();
        static final Map<Integer, String> WEAR = new HashMap<>();
        static {
            PHONE.put(76, "Apple"); PHONE.put(117, "Samsung"); PHONE.put(224, "Google");
            PHONE.put(911, "Xiaomi"); PHONE.put(637, "Huawei"); PHONE.put(1255, "OnePlus");
            WEAR.put(135, "Garmin"); WEAR.put(343, "Amazfit"); WEAR.put(0x0171, "Amazon"); WEAR.put(0x0310, "Fitbit");
        }
        static final String[] PHONE_W = {"iphone", "galaxy", "pixel", "phone", "oneplus", "moto", "redmi"};
        static final String[] WEAR_W = {"watch", "band", "airpods", "buds", "beats", "fit", "headphone", "earbud", "wh-", "wf-"};
        static final String[] FIXED_W = {"series", "tv", "printer", "roku", "echo", "speaker", "stereo", "soundbar", "bulb", "plug", "cam"};

        static boolean any(String n, String[] ws) { for (String w : ws) if (n.contains(w)) return true; return false; }

        static final Map<String, String[]> TRACKER_UUID = new HashMap<>();
        static final String[] CAMERA_W = {"flock", "axon", "bodycam", "body cam", "ray-ban", "rayban",
            "meta view", "gopro", "insta360", "wyze", "arlo", "ring", "nest cam", "reolink", "eufycam"};
        static {
            TRACKER_UUID.put("fd44", new String[]{"AirTag / Find My", "possible"});
            TRACKER_UUID.put("feed", new String[]{"Tile tracker", "high"});
            TRACKER_UUID.put("feec", new String[]{"Tile tracker", "high"});
            TRACKER_UUID.put("fd84", new String[]{"Tile tracker", "high"});
            TRACKER_UUID.put("fd5a", new String[]{"Samsung SmartTag", "high"});
            TRACKER_UUID.put("fe33", new String[]{"Chipolo", "high"});
        }

        static String[] defense(String name, List<String> uuids) {
            String n = name.toLowerCase(Locale.ROOT);
            if (n.contains("airtag")) return new String[]{"tracker", "AirTag", "high"};
            if (n.contains("tile")) return new String[]{"tracker", "Tile tracker", "high"};
            if (n.contains("smarttag")) return new String[]{"tracker", "Samsung SmartTag", "high"};
            if (n.contains("chipolo")) return new String[]{"tracker", "Chipolo", "high"};
            for (String w : CAMERA_W) if (n.contains(w)) return new String[]{"camera", name, "high"};
            for (String u : uuids) { String[] t = TRACKER_UUID.get(u); if (t != null) return new String[]{"tracker", t[0], t[1]}; }
            return new String[]{null, null, null};
        }

        static String[] of(String name, List<Integer> mfr) {
            String n = name.toLowerCase(Locale.ROOT);
            if (any(n, FIXED_W)) return new String[]{"fixed", ""};
            if (any(n, PHONE_W)) return new String[]{"phone", ""};
            if (any(n, WEAR_W)) return new String[]{"wearable", ""};
            for (int m : mfr) {
                if (PHONE.containsKey(m)) return new String[]{"phone", PHONE.get(m)};
                if (WEAR.containsKey(m)) return new String[]{"wearable", WEAR.get(m)};
            }
            return new String[]{"other", ""};
        }
    }
}
