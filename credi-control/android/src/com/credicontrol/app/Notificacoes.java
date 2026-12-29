package com.credicontrol.app;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Calendar;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * Avisos de recebimento e de cliente atrasado no celular.
 *
 * Os dados vivem no localStorage do WebView, então o JavaScript envia ao
 * nativo (ponte AndroidBridge.syncVencimentos) a lista de parcelas e
 * cobranças de juros (sem amortização) ainda não pagas sempre que algo
 * muda e ao abrir o app. A lista fica guardada em SharedPreferences e
 * alarmes diários às 8h, 12h, 16h e 20h (janela inexata, sem precisar
 * da permissão especial de alarme exato) disparam o receiver:
 *  - quem vence hoje é avisado uma vez por dia (a partir das 8h);
 *  - quem está atrasado é avisado de novo a cada 4 horas em horário
 *    comercial (8h, 12h, 16h e 20h), uma notificação por cobrança,
 *    agrupadas, com nome, valor e vencimento.
 * A faixa de cada horário vale por 2 horas (recuperação se o celular
 * estava desligado/ocupado na hora certa), sem acordar de madrugada.
 */
public final class Notificacoes {

    static final String PREFS = "credi_notificacoes";
    static final String KEY_VENCIMENTOS = "vencimentos_json";
    static final String KEY_JA_AVISADOS = "ja_avisados";
    static final String KEY_ATRASADO_AVISADO = "atrasado_avisado_em";
    static final String KEY_PERMISSAO_PEDIDA = "permissao_pedida";
    private static final String CANAL = "recebimentos";
    private static final String CANAL_ATRASADOS = "atrasados";
    private static final String GRUPO_ATRASADOS = "credi_atrasados";
    static final int HORA_AVISO = 8;
    static final int[] HORARIOS = {8, 12, 16, 20};
    private static final int MAX_ATRASADOS_INDIVIDUAIS = 20;

    private Notificacoes() {}

    // ------------------------------------------------------------- lógica pura
    static boolean venceHoje(String vencimentoIso, String hojeIso) {
        return vencimentoIso != null && vencimentoIso.equals(hojeIso);
    }

    static boolean estaAtrasado(String vencimentoIso, String hojeIso) {
        return vencimentoIso != null && hojeIso != null
                && vencimentoIso.compareTo(hojeIso) < 0;
    }

    /** Faixa do alerta de atrasado (8/12/16/20, vale por 2h) ou -1. */
    static int faixaAtrasado(int hora) {
        for (int h : HORARIOS) {
            if (hora >= h && hora < h + 2) return h;
        }
        return -1;
    }

    static String formatarBRL(long centavos) {
        long abs = Math.abs(centavos);
        String reais = String.valueOf(abs / 100);
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < reais.length(); i++) {
            if (i > 0 && (reais.length() - i) % 3 == 0) sb.append('.');
            sb.append(reais.charAt(i));
        }
        return (centavos < 0 ? "-" : "") + "R$ " + sb
                + String.format(Locale.US, ",%02d", abs % 100);
    }

    static String formatarData(String iso) {
        if (iso == null || iso.length() != 10) return String.valueOf(iso);
        return iso.substring(8, 10) + "/" + iso.substring(5, 7)
                + "/" + iso.substring(0, 4);
    }

    static String mensagem(String cliente, long valorCentavos, int numero) {
        return mensagem(cliente, valorCentavos, numero, null);
    }

    /**
     * Com "rotulo" no JSON (ex.: "juros do mês", "juros de 10 dias"),
     * usa "(juros de 10 dias)" em vez de "(Nª parcela)".
     * Sem rotulo, o formato das parcelas normais não muda.
     */
    static String detalheCobranca(int numero, String rotulo) {
        return (rotulo != null && !rotulo.trim().isEmpty())
                ? "cobrança " + numero + " (" + rotulo.trim() + ")"
                : "parcela " + numero;
    }

    static String mensagem(String cliente, long valorCentavos, int numero,
                           String rotulo) {
        return "Hoje é dia de vencimento do cliente " + cliente + " — "
                + formatarBRL(valorCentavos) + ", "
                + detalheCobranca(numero, rotulo);
    }

    static String mensagemAtrasado(String cliente, long valorCentavos,
                                   String vencimentoIso, int numero,
                                   String rotulo) {
        return "Cliente " + cliente + " está com pagamento atrasado — "
                + formatarBRL(valorCentavos) + ", venceu dia "
                + formatarData(vencimentoIso) + ", "
                + detalheCobranca(numero, rotulo);
    }

    static String hojeIso() {
        Calendar c = Calendar.getInstance();
        return String.format(Locale.US, "%04d-%02d-%02d",
                c.get(Calendar.YEAR), c.get(Calendar.MONTH) + 1,
                c.get(Calendar.DAY_OF_MONTH));
    }

    /** Próximo horário de checagem (8/12/16/20) a partir de agora. */
    static long proximoHorarioMillis(long agoraMillis) {
        Calendar base = Calendar.getInstance();
        base.setTimeInMillis(agoraMillis);
        for (int dia = 0; dia <= 1; dia++) {
            for (int hora : HORARIOS) {
                Calendar quando = (Calendar) base.clone();
                quando.add(Calendar.DAY_OF_MONTH, dia);
                quando.set(Calendar.HOUR_OF_DAY, hora);
                quando.set(Calendar.MINUTE, 0);
                quando.set(Calendar.SECOND, 0);
                quando.set(Calendar.MILLISECOND, 0);
                if (quando.getTimeInMillis() > agoraMillis) {
                    return quando.getTimeInMillis();
                }
            }
        }
        return agoraMillis + 4L * 60 * 60 * 1000;
    }

    // ------------------------------------------------------------- agendamento
    /** Agenda a próxima checagem (8h/12h/16h/20h), janela de até 1 hora. */
    static void agendar(Context ctx) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        long quando = proximoHorarioMillis(System.currentTimeMillis());
        Intent intent = new Intent(ctx, LembreteReceiver.class);
        PendingIntent pi = PendingIntent.getBroadcast(
                ctx, 2001, intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        // Janela inexata: não exige SCHEDULE_EXACT_ALARM e dispara dentro
        // da faixa do horário (fabricantes com economia de bateria podem
        // atrasar um pouco).
        am.setWindow(AlarmManager.RTC_WAKEUP, quando, 60 * 60 * 1000L, pi);
    }

    static void guardarVencimentos(Context ctx, String json) {
        prefs(ctx).edit().putString(KEY_VENCIMENTOS, json == null ? "[]" : json).apply();
        agendar(ctx);
        // Se o app for aberto depois das 8h num dia de recebimento e o
        // alarme ainda não tiver avisado, avisa agora (sem repetir).
        if (Calendar.getInstance().get(Calendar.HOUR_OF_DAY) >= HORA_AVISO) {
            mostrarDeHoje(ctx);
        }
        // Idem para atrasados, se estiver numa faixa de 4h ainda não avisada.
        mostrarAtrasados(ctx);
    }

    // ------------------------------------------------------------- notificações
    static boolean permissaoConcedida(Context ctx) {
        if (Build.VERSION.SDK_INT >= 33) {
            return ctx.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                    == PackageManager.PERMISSION_GRANTED;
        }
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        return nm != null && nm.areNotificationsEnabled();
    }

    private static JSONArray lerVencimentos(Context ctx) {
        try {
            return new JSONArray(prefs(ctx).getString(KEY_VENCIMENTOS, "[]"));
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    private static PendingIntent abrirApp(Context ctx, String chave) {
        Intent abrir = new Intent(ctx, MainActivity.class);
        abrir.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        return PendingIntent.getActivity(
                ctx, chave.hashCode(), abrir,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    /** Mostra uma notificação por cliente que vence hoje (sem repetir). */
    static void mostrarDeHoje(Context ctx) {
        SharedPreferences p = prefs(ctx);
        String hoje = hojeIso();
        Set<String> jaAvisados = new HashSet<>(
                p.getStringSet(KEY_JA_AVISADOS, new HashSet<String>()));
        // Limpa avisos de dias anteriores para o conjunto não crescer.
        jaAvisados.removeIf(k -> !k.startsWith(hoje + "|"));

        JSONArray lista = lerVencimentos(ctx);
        if (!permissaoConcedida(ctx)) {
            // Não marca como avisado: se a permissão for ativada ainda hoje,
            // o próximo abrir/sincronizar mostra o aviso.
            p.edit().putStringSet(KEY_JA_AVISADOS, jaAvisados).apply();
            return;
        }
        criarCanais(ctx);
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;

        for (int i = 0; i < lista.length(); i++) {
            JSONObject item = lista.optJSONObject(i);
            if (item == null) continue;
            String vencimento = item.optString("vencimento", "");
            if (!venceHoje(vencimento, hoje)) continue;
            String cliente = item.optString("cliente", "Cliente");
            long valor = item.optLong("valorCentavos", 0);
            int numero = item.optInt("numero", 1);
            String rotulo = item.optString("rotulo", "");
            String chave = hoje + "|" + cliente + "|" + numero + "|" + valor
                    + (rotulo.isEmpty() ? "" : "|" + rotulo);
            if (jaAvisados.contains(chave)) continue;
            jaAvisados.add(chave);

            String texto = mensagem(cliente, valor, numero, rotulo);
            Notification n = new Notification.Builder(ctx, CANAL)
                    .setSmallIcon(android.R.drawable.stat_notify_chat)
                    .setContentTitle("Credi Control — recebimento de hoje")
                    .setContentText(texto)
                    .setStyle(new Notification.BigTextStyle().bigText(texto))
                    .setContentIntent(abrirApp(ctx, chave))
                    .setAutoCancel(true)
                    .build();
            nm.notify(chave.hashCode(), n);
        }
        p.edit().putStringSet(KEY_JA_AVISADOS, jaAvisados).apply();
    }

    /**
     * Avisa quem está atrasado, uma vez por faixa de 4h (8/12/16/20):
     * uma notificação por cobrança (nome, valor e vencimento), agrupadas
     * com um resumo. Fora das faixas (madrugada), não avisa.
     */
    static void mostrarAtrasados(Context ctx) {
        int faixa = faixaAtrasado(Calendar.getInstance().get(Calendar.HOUR_OF_DAY));
        if (faixa < 0) return;
        SharedPreferences p = prefs(ctx);
        String hoje = hojeIso();
        String chaveFaixa = hoje + "T" + String.format(Locale.US, "%02d", faixa);
        if (chaveFaixa.equals(p.getString(KEY_ATRASADO_AVISADO, ""))) return;
        if (!permissaoConcedida(ctx)) return; // tenta de novo na próxima faixa/abertura

        JSONArray lista = lerVencimentos(ctx);
        List<JSONObject> atrasados = new ArrayList<>();
        for (int i = 0; i < lista.length(); i++) {
            JSONObject item = lista.optJSONObject(i);
            if (item == null) continue;
            if (estaAtrasado(item.optString("vencimento", ""), hoje)) {
                atrasados.add(item);
            }
        }
        if (atrasados.isEmpty()) return;
        Collections.sort(atrasados, new Comparator<JSONObject>() {
            @Override
            public int compare(JSONObject a, JSONObject b) {
                int c = a.optString("vencimento", "")
                        .compareTo(b.optString("vencimento", ""));
                if (c != 0) return c;
                return a.optString("cliente", "")
                        .compareTo(b.optString("cliente", ""));
            }
        });

        criarCanais(ctx);
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;

        int individuais = Math.min(atrasados.size(), MAX_ATRASADOS_INDIVIDUAIS);
        Notification.InboxStyle resumo = new Notification.InboxStyle()
                .setBigContentTitle(atrasados.size() == 1
                        ? "1 cliente atrasado"
                        : atrasados.size() + " cobranças atrasadas");
        for (int i = 0; i < atrasados.size(); i++) {
            JSONObject item = atrasados.get(i);
            String cliente = item.optString("cliente", "Cliente");
            long valor = item.optLong("valorCentavos", 0);
            int numero = item.optInt("numero", 1);
            String rotulo = item.optString("rotulo", "");
            String vencimento = item.optString("vencimento", "");
            String texto = mensagemAtrasado(cliente, valor, vencimento,
                                            numero, rotulo);
            resumo.addLine(texto);
            if (i >= individuais) continue;
            String chave = "atrasado|" + chaveFaixa + "|" + cliente + "|"
                    + numero + "|" + valor + "|" + vencimento;
            Notification n = new Notification.Builder(ctx, CANAL_ATRASADOS)
                    .setSmallIcon(android.R.drawable.stat_notify_chat)
                    .setContentTitle("Credi Control — cliente atrasado")
                    .setContentText(texto)
                    .setStyle(new Notification.BigTextStyle().bigText(texto))
                    .setContentIntent(abrirApp(ctx, chave))
                    .setAutoCancel(true)
                    .setGroup(GRUPO_ATRASADOS)
                    .build();
            nm.notify(chave.hashCode(), n);
        }
        if (atrasados.size() > 1) {
            String titulo = atrasados.size() + " cobranças atrasadas";
            Notification n = new Notification.Builder(ctx, CANAL_ATRASADOS)
                    .setSmallIcon(android.R.drawable.stat_notify_chat)
                    .setContentTitle("Credi Control — clientes atrasados")
                    .setContentText(titulo)
                    .setStyle(resumo)
                    .setContentIntent(abrirApp(ctx, "atrasado-resumo|" + chaveFaixa))
                    .setAutoCancel(true)
                    .setGroup(GRUPO_ATRASADOS)
                    .setGroupSummary(true)
                    .build();
            nm.notify(("atrasado-resumo|" + chaveFaixa).hashCode(), n);
        }
        p.edit().putString(KEY_ATRASADO_AVISADO, chaveFaixa).apply();
    }

    private static void criarCanais(Context ctx) {
        NotificationManager nm =
                (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        if (nm.getNotificationChannel(CANAL) == null) {
            NotificationChannel canal = new NotificationChannel(
                    CANAL, "Recebimentos do dia", NotificationManager.IMPORTANCE_HIGH);
            canal.setDescription("Avisa no dia em que um cliente tem parcela ou juros para pagar.");
            nm.createNotificationChannel(canal);
        }
        if (nm.getNotificationChannel(CANAL_ATRASADOS) == null) {
            NotificationChannel canal = new NotificationChannel(
                    CANAL_ATRASADOS, "Clientes atrasados",
                    NotificationManager.IMPORTANCE_HIGH);
            canal.setDescription("A cada 4 horas em horário comercial (8h, 12h, 16h e 20h), avisa quem está atrasado.");
            nm.createNotificationChannel(canal);
        }
    }

    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }
}
