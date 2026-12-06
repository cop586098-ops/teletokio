package com.teletok.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.UUID;

public class MainActivity extends Activity {
    private static final int REQ_ARCHIVO = 7;
    private WebView web;
    private ValueCallback<Uri[]> selector;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);

        web.setWebViewClient(new WebViewClient());
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onJsAlert(WebView v, String url, String msg, final JsResult r) {
                new AlertDialog.Builder(MainActivity.this).setMessage(msg)
                        .setPositiveButton("Aceptar", (d, w) -> r.confirm())
                        .setOnCancelListener(d -> r.cancel()).show();
                return true;
            }

            @Override
            public boolean onJsConfirm(WebView v, String url, String msg, final JsResult r) {
                new AlertDialog.Builder(MainActivity.this).setMessage(msg)
                        .setPositiveButton("Aceptar", (d, w) -> r.confirm())
                        .setNegativeButton("Cancelar", (d, w) -> r.cancel())
                        .setOnCancelListener(d -> r.cancel()).show();
                return true;
            }

            @Override
            public boolean onJsPrompt(WebView v, String url, String msg, String def, final JsPromptResult r) {
                final EditText campo = new EditText(MainActivity.this);
                campo.setText(def);
                new AlertDialog.Builder(MainActivity.this).setMessage(msg).setView(campo)
                        .setPositiveButton("Aceptar", (d, w) -> r.confirm(campo.getText().toString()))
                        .setNegativeButton("Cancelar", (d, w) -> r.cancel())
                        .setOnCancelListener(d -> r.cancel()).show();
                return true;
            }

            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (selector != null) selector.onReceiveValue(null);
                selector = cb;
                try {
                    startActivityForResult(p.createIntent(), REQ_ARCHIVO);
                } catch (Exception e) {
                    selector = null;
                    return false;
                }
                return true;
            }
        });

        final PyObject modulo = Python.getInstance().getModule("main");
        // si el proceso sigue vivo (cerraste y reabriste la app) Python devuelve el mismo servidor
        java.util.List<PyObject> par = modulo.callAttr("iniciar", getFilesDir().getAbsolutePath(),
                puertoLibre(), UUID.randomUUID().toString().replace("-", "")).asList();
        final int puerto = par.get(0).toInt();
        final String token = par.get(1).toString();

        final String url = "http://127.0.0.1:" + puerto + "/?token=" + token;
        new Thread(() -> {
            boolean listo = esperarServidor(puerto, 90000);
            runOnUiThread(() -> {
                if (listo) {
                    web.loadUrl(url);
                } else {
                    String err = modulo.callAttr("error").toString();
                    String html = "<html><body style='background:#000;color:#fff;font-family:sans-serif;padding:16px'>"
                            + "<h3>TeleTok no pudo iniciar</h3><pre style='white-space:pre-wrap;font-size:11px;color:#f88'>"
                            + android.text.TextUtils.htmlEncode(err.isEmpty() ? "El servidor interno no respondió." : err)
                            + "</pre></body></html>";
                    web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
                }
            });
        }).start();
    }

    private static int puertoLibre() {
        try (ServerSocket ss = new ServerSocket(0)) {
            return ss.getLocalPort();
        } catch (Exception e) {
            return 8765;
        }
    }

    private static boolean esperarServidor(int puerto, long maxMs) {
        long fin = System.currentTimeMillis() + maxMs;
        while (System.currentTimeMillis() < fin) {
            try (Socket sk = new Socket()) {
                sk.connect(new InetSocketAddress("127.0.0.1", puerto), 300);
                return true;
            } catch (Exception e) {
                try { Thread.sleep(300); } catch (InterruptedException ie) { return false; }
            }
        }
        return false;
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        if (req == REQ_ARCHIVO && selector != null) {
            selector.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(res, data));
            selector = null;
        } else {
            super.onActivityResult(req, res, data);
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
