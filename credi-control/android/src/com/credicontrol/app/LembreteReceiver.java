package com.credicontrol.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Disparado às 8h/12h/16h/20h: avisa quem vence hoje, quem está
 * atrasado e reagenda a próxima faixa. */
public class LembreteReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        Notificacoes.mostrarDeHoje(context);
        Notificacoes.mostrarAtrasados(context);
        Notificacoes.agendar(context); // próxima faixa (8h/12h/16h/20h)
    }
}
