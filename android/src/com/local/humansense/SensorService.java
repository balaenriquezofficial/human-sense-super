package com.local.humansense;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

/** Keeps sensing while the app is minimized, with a status notification. */
public class SensorService extends Service {
    static final String CHANNEL = "humansense";
    static final String ACTION_STOP = "com.local.humansense.STOP";
    static final int ID = 1;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean wasPresence;

    private final Runnable refresh = new Runnable() {
        @Override public void run() {
            SensorEngine e = SensorEngine.get(SensorService.this);
            boolean p = e.isPresence();
            getSystemService(NotificationManager.class).notify(ID, build(e.summary(), p && !wasPresence));
            wasPresence = p;
            ui.postDelayed(this, 2000);
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        NotificationChannel ch = new NotificationChannel(CHANNEL, "Human Sense Super", NotificationManager.IMPORTANCE_LOW);
        ch.setDescription("Shows what the sensor sees while minimized");
        nm.createNotificationChannel(ch);
    }

    private Notification build(String text, boolean alert) {
        Intent open = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pOpen = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Intent stop = new Intent(this, SensorService.class).setAction(ACTION_STOP);
        PendingIntent pStop = PendingIntent.getService(this, 1, stop, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle("Human Sense Super")
                .setContentText(text)
                .setContentIntent(pOpen)
                .setOngoing(true)
                .setOnlyAlertOnce(!alert)
                .addAction(new Notification.Action.Builder(null, "STOP", pStop).build())
                .build();
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            SensorEngine.get(this).stop();
            ui.removeCallbacks(refresh);
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
            return START_NOT_STICKY;
        }
        Notification n = build("Starting...", false);
        if (Build.VERSION.SDK_INT >= 29) startForeground(ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
        else startForeground(ID, n);
        SensorEngine.get(this).start();
        ui.removeCallbacks(refresh);
        ui.post(refresh);
        return START_STICKY;
    }

    @Override public void onDestroy() {
        ui.removeCallbacks(refresh);
        SensorEngine.get(this).stop();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
