package com.credicontrol.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.provider.Settings;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.print.PrintAttributes;
import android.print.PrintDocumentAdapter;
import android.print.PrintManager;
import android.provider.MediaStore;
import android.view.ViewGroup;
import android.webkit.JavascriptInterface;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * Credi Control — casca Android mínima.
 * Carrega o HTML único (assets/index.html) num WebView, com localStorage
 * ligado (os dados ficam salvos no aparelho) e pontes para:
 *  - exportar backup .json (salva na pasta Downloads)
 *  - imprimir / salvar extrato em PDF (window.print -> PrintManager)
 *  - importar backup (seletor de arquivo do Android)
 *  - alert/confirm do JavaScript
 *  - botão voltar navegando dentro do app antes de fechar
 */
public class MainActivity extends Activity {

    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;
    private static final int REQ_FILE = 1001;
    private static final int REQ_STORAGE = 1002;
    private static final int REQ_NOTIFICATIONS = 1003;

    // JS injetado após carregar a página: adapta download/print/voltar
    // sem alterar o HTML original.
    private static final String BRIDGE_JS =
        "(function(){"
        + "if(window.__ccBridge)return;window.__ccBridge=true;"
        + "var blobs={};var orig=URL.createObjectURL.bind(URL);"
        + "URL.createObjectURL=function(b){var u=orig(b);blobs[u]=b;return u;};"
        + "document.addEventListener('click',function(ev){"
        + "var a=(ev.target&&ev.target.closest)?ev.target.closest('a[download]'):null;"
        + "if(!a)return;var b=blobs[a.href];if(!b)return;"
        + "ev.preventDefault();ev.stopPropagation();"
        + "var r=new FileReader();"
        + "r.onload=function(){AndroidBridge.saveFile(a.download||'arquivo',String(r.result));};"
        + "r.readAsText(b);"
        + "},true);"
        + "window.print=function(){AndroidBridge.printPage();};"
        + "window.__ccVoltar=function(){try{"
        + "var menu=document.getElementById('menu');"
        + "if(!menu||menu.style.display==='none')return false;"
        + "if(typeof tela==='undefined'||tela==='inicio')return false;"
        + "tela=(tela==='detalhe'||tela==='editar')?'clientes':'inicio';"
        + "editandoId=null;mostrar();window.scrollTo(0,0);return true;"
        + "}catch(e){return false;}};"
        + "})();";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        webView = new WebView(this);
        webView.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));

        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);          // localStorage (dados do app)
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);            // assets via file://
        s.setAllowContentAccess(true);         // arquivo de backup importado
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setBuiltInZoomControls(false);
        s.setSupportZoom(false);

        webView.addJavascriptInterface(new Bridge(), "AndroidBridge");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                view.evaluateJavascript(BRIDGE_JS, null);
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            // Importar backup: abre o seletor de arquivos do Android
            @Override
            public boolean onShowFileChooser(WebView view,
                    ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("*/*");
                intent.putExtra(Intent.EXTRA_MIME_TYPES,
                        new String[]{"application/json", "text/plain", "*/*"});
                try {
                    startActivityForResult(intent, REQ_FILE);
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
                return true;
            }

            @Override
            public boolean onJsAlert(WebView view, String url, String message,
                                     final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setMessage(message)
                        .setPositiveButton("OK", (d, w) -> result.confirm())
                        .setOnCancelListener(d -> result.cancel())
                        .show();
                return true;
            }

            @Override
            public boolean onJsConfirm(WebView view, String url, String message,
                                       final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setMessage(message)
                        .setPositiveButton("OK", (d, w) -> result.confirm())
                        .setNegativeButton("Cancelar", (d, w) -> result.cancel())
                        .setOnCancelListener(d -> result.cancel())
                        .show();
                return true;
            }

            @Override
            public boolean onJsPrompt(WebView view, String url, String message,
                                      String defaultValue,
                                      final JsPromptResult result) {
                result.cancel();
                return true;
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition,
                                     mimeType, contentLength) ->
                Toast.makeText(this,
                        "Download não suportado aqui. Use Exportar backup.",
                        Toast.LENGTH_LONG).show());

        setContentView(webView);
        webView.loadUrl("file:///android_asset/index.html");

        // Aviso diário de recebimento (8h) + permissão de notificações
        Notificacoes.agendar(this);
        pedirPermissaoNotificacoesSePreciso();
    }

    /** Na primeira abertura, explica e pede a permissão de notificações. */
    private void pedirPermissaoNotificacoesSePreciso() {
        if (Build.VERSION.SDK_INT < 33) return; // Android antigo não pede
        if (Notificacoes.permissaoConcedida(this)) return;
        SharedPreferences p = Notificacoes.prefs(this);
        if (p.getBoolean(Notificacoes.KEY_PERMISSAO_PEDIDA, false)) return;
        p.edit().putBoolean(Notificacoes.KEY_PERMISSAO_PEDIDA, true).apply();
        new AlertDialog.Builder(this)
                .setTitle("Avisos de recebimento 🔔")
                .setMessage("O Credi Control pode avisar no celular, todo dia "
                        + "às 8h, quando um cliente tiver parcela para pagar "
                        + "naquele dia.\n\nQuer ativar as notificações?")
                .setPositiveButton("Ativar agora", (d, w) -> requestPermissions(
                        new String[]{android.Manifest.permission.POST_NOTIFICATIONS},
                        REQ_NOTIFICATIONS))
                .setNegativeButton("Agora não", null)
                .show();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_NOTIFICATIONS) {
            boolean ok = grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            Toast.makeText(this, ok
                    ? "Notificações ativadas. Avisaremos às 8h nos dias de recebimento."
                    : "Notificações desligadas. Dá para ativar depois em Configurações.",
                    Toast.LENGTH_LONG).show();
            if (ok) Notificacoes.agendar(this);
            if (webView != null) {
                webView.evaluateJavascript(
                        "if(window.__ccNotifAtualizar)window.__ccNotifAtualizar();", null);
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_FILE) {
            Uri[] result = null;
            if (resultCode == RESULT_OK && data != null && data.getData() != null) {
                result = new Uri[]{data.getData()};
            }
            if (fileCallback != null) {
                fileCallback.onReceiveValue(result);
                fileCallback = null;
            }
        }
    }

    @Override
    public void onBackPressed() {
        // Primeiro navega dentro do app (volta pra lista/início);
        // só fecha se já estiver na tela inicial ou no login.
        webView.evaluateJavascript(
                "window.__ccVoltar?window.__ccVoltar():false",
                value -> {
                    if (!"true".equals(value)) {
                        if (webView.canGoBack()) webView.goBack();
                        else finish();
                    }
                });
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    /** Ponte chamada pelo JavaScript da página. */
    public class Bridge {

        /** Salva texto (backup .json) na pasta Downloads. */
        @JavascriptInterface
        public void saveFile(final String name, final String content) {
            runOnUiThread(() -> {
                try {
                    String safe = name.replaceAll("[^A-Za-z0-9._-]", "_");
                    if (Build.VERSION.SDK_INT >= 29) {
                        ContentValues values = new ContentValues();
                        values.put(MediaStore.Downloads.DISPLAY_NAME, safe);
                        values.put(MediaStore.Downloads.MIME_TYPE, "application/json");
                        values.put(MediaStore.Downloads.RELATIVE_PATH,
                                Environment.DIRECTORY_DOWNLOADS);
                        Uri uri = getContentResolver().insert(
                                MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                        if (uri == null) throw new Exception("MediaStore recusou");
                        try (OutputStream out = getContentResolver().openOutputStream(uri)) {
                            out.write(content.getBytes(StandardCharsets.UTF_8));
                        }
                    } else {
                        if (checkSelfPermission(
                                android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
                                != PackageManager.PERMISSION_GRANTED) {
                            requestPermissions(new String[]{
                                    android.Manifest.permission.WRITE_EXTERNAL_STORAGE},
                                    REQ_STORAGE);
                            Toast.makeText(MainActivity.this,
                                    "Permita o acesso e toque em exportar de novo.",
                                    Toast.LENGTH_LONG).show();
                            return;
                        }
                        File dir = Environment.getExternalStoragePublicDirectory(
                                Environment.DIRECTORY_DOWNLOADS);
                        if (!dir.exists()) dir.mkdirs();
                        try (FileOutputStream out =
                                     new FileOutputStream(new File(dir, safe))) {
                            out.write(content.getBytes(StandardCharsets.UTF_8));
                        }
                    }
                    Toast.makeText(MainActivity.this,
                            "Backup salvo na pasta Downloads: " + safe,
                            Toast.LENGTH_LONG).show();
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this,
                            "Não consegui salvar o backup: " + e.getMessage(),
                            Toast.LENGTH_LONG).show();
                }
            });
        }

        /**
         * Recebe do JS a lista de parcelas não pagas (JSON) para o aviso
         * diário das 8h. Chamado ao abrir o app e sempre que os dados mudam.
         */
        @JavascriptInterface
        public void syncVencimentos(final String json) {
            runOnUiThread(() -> Notificacoes.guardarVencimentos(MainActivity.this, json));
        }

        /** "granted" ou "denied" — para a tela de Configurações. */
        @JavascriptInterface
        public String notificationStatus() {
            return Notificacoes.permissaoConcedida(MainActivity.this)
                    ? "granted" : "denied";
        }

        /** Botão "Ativar notificações" das Configurações. */
        @JavascriptInterface
        public void requestNotifications() {
            runOnUiThread(() -> {
                if (Notificacoes.permissaoConcedida(MainActivity.this)) {
                    Toast.makeText(MainActivity.this,
                            "As notificações já estão ativadas. 🔔",
                            Toast.LENGTH_SHORT).show();
                    return;
                }
                if (Build.VERSION.SDK_INT >= 33
                        && shouldShowRequestPermissionRationale(
                                android.Manifest.permission.POST_NOTIFICATIONS)) {
                    requestPermissions(
                            new String[]{android.Manifest.permission.POST_NOTIFICATIONS},
                            REQ_NOTIFICATIONS);
                } else if (Build.VERSION.SDK_INT >= 33
                        && !Notificacoes.prefs(MainActivity.this)
                                .getBoolean(Notificacoes.KEY_PERMISSAO_PEDIDA, false)) {
                    Notificacoes.prefs(MainActivity.this).edit()
                            .putBoolean(Notificacoes.KEY_PERMISSAO_PEDIDA, true).apply();
                    requestPermissions(
                            new String[]{android.Manifest.permission.POST_NOTIFICATIONS},
                            REQ_NOTIFICATIONS);
                } else {
                    // Negada de vez (ou Android antigo com aviso desligado):
                    // abre as configurações de notificação do app.
                    try {
                        Intent intent = new Intent(
                                Settings.ACTION_APP_NOTIFICATION_SETTINGS);
                        intent.putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
                        startActivity(intent);
                        Toast.makeText(MainActivity.this,
                                "Ative as notificações do Credi Control aqui.",
                                Toast.LENGTH_LONG).show();
                    } catch (Exception e) {
                        Toast.makeText(MainActivity.this,
                                "Abra Ajustes > Aplicativos > Credi Control > "
                                        + "Notificações e ative.",
                                Toast.LENGTH_LONG).show();
                    }
                }
            });
        }

        /** window.print() -> tela de impressão do Android (Salvar como PDF). */
        @JavascriptInterface
        public void printPage() {
            runOnUiThread(() -> {
                PrintManager pm = (PrintManager) getSystemService(PRINT_SERVICE);
                PrintDocumentAdapter adapter =
                        webView.createPrintDocumentAdapter("Credi Control - Extrato");
                pm.print("Credi Control - Extrato", adapter,
                        new PrintAttributes.Builder().build());
            });
        }
    }
}
