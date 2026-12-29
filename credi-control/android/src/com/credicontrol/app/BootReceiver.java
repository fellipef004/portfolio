package com.credicontrol.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Depois que o celular reinicia, reagenda os avisos (8h/12h/16h/20h). */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) {
            Notificacoes.agendar(context);
        }
    }
}
