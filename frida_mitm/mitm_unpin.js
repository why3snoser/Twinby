/*
 * mitm_unpin.js — Universal SSL-unpinning so ALL Twinby traffic can be
 * routed through mitmproxy on BlueStacks (x86_64).
 *
 * This script does NOT redirect traffic — that's done at the network
 * level (Android system HTTP proxy pointed at mitmproxy on the host,
 * see SETUP.md). Its only job is to stop the app from rejecting
 * mitmproxy's TLS certificate, at every layer an Android/Flutter app
 * commonly validates certs:
 *
 *   1. javax.net.ssl.X509TrustManager (any custom implementation)
 *   2. Conscrypt's TrustManagerImpl (the platform default — patched so
 *      traffic is trusted even if the app never defines its own
 *      TrustManager at all)
 *   3. OkHttp3 CertificatePinner (explicit pinning, if present)
 *   4. WebView SSL errors
 *   5. SSLContext.init() — forces every SSLContext the app creates to
 *      use our all-trusting TrustManager instead of whatever it passed
 *   6. HostnameVerifier
 *   7. Native BoringSSL, best-effort: any exported SSL_CTX_set_verify /
 *      SSL_CTX_set_custom_verify / SSL_set_custom_verify / X509_verify_cert
 *      found in ANY loaded module — covers Flutter's libflutter.so, whose
 *      symbol table is typically less stripped than the app's own
 *      libapp.so (Dart AOT snapshot).
 *
 * Twinby is a Flutter app: its actual HTTP calls go through dart:io,
 * which uses a BoringSSL copy statically linked into libflutter.so, NOT
 * the Java javax.net.ssl stack. Hooks 1-6 are still worth installing
 * (cheap, and cover any Java-side networking / WebView use), but #7 is
 * the one that matters most here. If #7 finds nothing (fully stripped,
 * no exported verify symbols), dart:io's cert check cannot be bypassed
 * by this generic approach — a build-specific pattern scan of
 * libflutter.so (like the earlier twpd-focused scripts in this project
 * did for libapp.so) would be the next step. Run this first, check the
 * console log for "[native]" lines, then look at whether mitmproxy
 * actually sees decrypted requests before going further.
 *
 * Usage:
 *   frida -U -f com.twinby -l mitm_unpin.js --no-pause
 *
 * Requires frida-server already running on the BlueStacks instance
 * (adb connected, "frida-ps -U" lists processes).
 */

"use strict";

function log(msg) { console.log("[unpin] " + msg); }

// ─── 1+2+3+5+6: Java-layer TrustManager / OkHttp / SSLContext / HostnameVerifier ───

function hookJavaLayer() {
    Java.perform(function () {

        // --- 1+2: Patch every X509TrustManager (custom or Conscrypt's own) so
        // checkServerTrusted/checkClientTrusted never throw.
        try {
            const X509TrustManager = Java.use("javax.net.ssl.X509TrustManager");
            const TrustManagerImpl = Java.use("com.android.org.conscrypt.TrustManagerImpl");

            // Conscrypt's internal verifyChain is what actually runs on a stock
            // TrustManager even when the app wrote no custom code at all.
            TrustManagerImpl.verifyChain.implementation = function (untrustedChain, trustAnchorChain, host, clientAuth, ocspData, tlsSctData) {
                log("TrustManagerImpl.verifyChain() bypassed for host=" + host);
                return untrustedChain;
            };
            log("Hooked TrustManagerImpl.verifyChain");
        } catch (e) {
            log("TrustManagerImpl hook failed (ok if not present): " + e);
        }

        try {
            const TrustManagerImpl2 = Java.use("com.android.org.conscrypt.TrustManagerImpl");
            TrustManagerImpl2.checkTrustedRecursive.implementation = function (certs, host, clientAuth, untrustedChain, trustAnchorChain, used) {
                log("TrustManagerImpl.checkTrustedRecursive() bypassed for host=" + host);
                return Java.use("java.util.ArrayList").$new();
            };
            log("Hooked TrustManagerImpl.checkTrustedRecursive");
        } catch (e) {
            log("checkTrustedRecursive hook failed (ok if not present): " + e);
        }

        // --- Any app-defined custom X509TrustManager class: enumerate loaded
        // classes implementing the interface and patch the two check methods.
        try {
            Java.enumerateLoadedClassesSync().forEach(function (className) {
                if (className.indexOf("TrustManager") === -1) return;
                let TM;
                try { TM = Java.use(className); } catch (e) { return; }
                try {
                    TM.checkServerTrusted.overloads.forEach(function (ov) {
                        ov.implementation = function () {
                            log("Custom TrustManager.checkServerTrusted() bypassed: " + className);
                        };
                    });
                } catch (e) {}
                try {
                    TM.checkClientTrusted.overloads.forEach(function (ov) {
                        ov.implementation = function () {
                            log("Custom TrustManager.checkClientTrusted() bypassed: " + className);
                        };
                    });
                } catch (e) {}
            });
        } catch (e) {
            log("Custom TrustManager enumeration failed: " + e);
        }

        // --- 5: SSLContext.init — swap in an all-trusting TrustManager no
        // matter what the app passed, so even a from-scratch SSLContext with
        // a pinned/custom TrustManager array ends up trusting everything.
        try {
            const SSLContext = Java.use("javax.net.ssl.SSLContext");
            const X509TrustManagerSpi = Java.registerClass({
                name: "com.unpin.TrustAll",
                implements: [X509TrustManager],
                methods: {
                    checkClientTrusted: function () {},
                    checkServerTrusted: function () {},
                    getAcceptedIssuers: function () { return []; }
                }
            });
            const trustAllManagers = [X509TrustManagerSpi.$new()];

            SSLContext.init.overload(
                "[Ljavax.net.ssl.KeyManager;", "[Ljavax.net.ssl.TrustManager;", "java.security.SecureRandom"
            ).implementation = function (keyManagers, trustManagers, secureRandom) {
                log("SSLContext.init() — TrustManager[] replaced with all-trusting");
                this.init(keyManagers, Java.array("Ljavax.net.ssl.TrustManager;", trustAllManagers), secureRandom);
            };
            log("Hooked SSLContext.init");
        } catch (e) {
            log("SSLContext.init hook failed: " + e);
        }

        // --- 6: HostnameVerifier — accept any hostname
        try {
            const HostnameVerifier = Java.use("javax.net.ssl.HostnameVerifier");
            const AllowAllHostnameVerifier = Java.registerClass({
                name: "com.unpin.AllowAllHostnameVerifier",
                implements: [HostnameVerifier],
                methods: { verify: function () { return true; } }
            });
            const HttpsURLConnection = Java.use("javax.net.ssl.HttpsURLConnection");
            HttpsURLConnection.setDefaultHostnameVerifier.overload("javax.net.ssl.HostnameVerifier")
                .implementation = function (hv) {
                log("HttpsURLConnection.setDefaultHostnameVerifier() replaced");
                this.setDefaultHostnameVerifier(AllowAllHostnameVerifier.$new());
            };
            HttpsURLConnection.setHostnameVerifier.implementation = function (hv) {
                log("HttpsURLConnection.setHostnameVerifier() (instance) replaced");
                this.setHostnameVerifier(AllowAllHostnameVerifier.$new());
            };
        } catch (e) {
            log("HostnameVerifier hook failed: " + e);
        }

        // --- 3: OkHttp3 CertificatePinner — explicit pinning, if the app uses it
        try {
            const CertificatePinner = Java.use("okhttp3.CertificatePinner");
            CertificatePinner.check.overload("java.lang.String", "java.util.List").implementation = function (host, certs) {
                log("okhttp3.CertificatePinner.check(String, List) bypassed for " + host);
            };
        } catch (e) { /* okhttp3 not present / different overload set — fine */ }
        try {
            const CertificatePinner2 = Java.use("okhttp3.CertificatePinner");
            CertificatePinner2.check$okhttp.implementation = function (host, certsFn) {
                log("okhttp3.CertificatePinner.check$okhttp bypassed for " + host);
            };
        } catch (e) {}

        // --- 4: WebView SSL errors
        try {
            const WebViewClient = Java.use("android.webkit.WebViewClient");
            WebViewClient.onReceivedSslError.implementation = function (view, handler, error) {
                log("WebViewClient.onReceivedSslError() bypassed, proceeding");
                handler.proceed();
            };
        } catch (e) {
            log("WebViewClient hook failed (ok if no WebView used): " + e);
        }

        log("Java-layer hooks installed");
    });
}

// ─── 7: Native BoringSSL — best-effort, any loaded module ───

function hookNativeBoringSsl() {
    const targets = [
        // name, argIndex-of-return-success-when-forced
        "SSL_CTX_set_verify",
        "SSL_set_verify",
    ];
    const modules = Process.enumerateModules();
    log("Scanning " + modules.length + " modules for native TLS-verify exports...");

    let hookCount = 0;

    for (const m of modules) {
        // SSL_CTX_set_verify(SSL_CTX *ctx, int mode, callback) /
        // SSL_set_verify(SSL *ssl, int mode, callback)
        // Force mode=SSL_VERIFY_NONE (0) and callback=NULL so the handshake
        // never calls into the real verification logic at all.
        for (const fn of targets) {
            let addr = null;
            try { addr = Module.findExportByName(m.name, fn); } catch (e) { continue; }
            if (!addr) continue;
            hookCount++;
            log("[native] hooking " + fn + " in " + m.name + " at " + addr);
            try {
                Interceptor.attach(addr, {
                    onEnter: function (args) {
                        args[1] = ptr(0); // SSL_VERIFY_NONE
                        args[2] = ptr(0); // no callback
                    }
                });
            } catch (e) {
                log("[native] failed to attach " + fn + " in " + m.name + ": " + e);
            }
        }

        // X509_verify_cert(X509_STORE_CTX *ctx) -> int (1 = ok)
        try {
            const addr = Module.findExportByName(m.name, "X509_verify_cert");
            if (addr) {
                hookCount++;
                log("[native] hooking X509_verify_cert in " + m.name + " at " + addr);
                Interceptor.replace(addr, new NativeCallback(function () { return 1; }, "int", ["pointer"]));
            }
        } catch (e) {}

        // SSL_CTX_set_custom_verify / SSL_set_custom_verify (BoringSSL-specific):
        // void SSL_CTX_set_custom_verify(SSL_CTX *ctx, int mode, callback)
        // where callback returns ssl_verify_ok (0) / ssl_verify_invalid (1) /
        // ssl_verify_retry (2). We can't safely force these to a no-op without
        // knowing the exact calling convention per build, so just log that
        // they exist — if dart:io's handshake goes through one of these and
        // SSL_get_verify_result still rejects it, that confirms this is the
        // layer stopping us and the next step is a direct pattern-scan hook
        // on it (like this project already does for libapp.so elsewhere).
        for (const fn of ["SSL_CTX_set_custom_verify", "SSL_set_custom_verify"]) {
            try {
                const addr = Module.findExportByName(m.name, fn);
                if (addr) log("[native] found (not patched, logging only) " + fn + " in " + m.name + " at " + addr);
            } catch (e) {}
        }
    }

    log("Native TLS-verify hooks installed: " + hookCount);
    if (hookCount === 0) {
        log("No exported SSL_CTX_set_verify/SSL_set_verify/X509_verify_cert found in any module.");
        log("dart:io's BoringSSL copy is likely fully stripped — Java-layer bypass above won't");
        log("help it either, since Flutter networking doesn't go through javax.net.ssl at all.");
        log("Check mitmproxy: if the TLS handshake with the app fails outright, a build-specific");
        log("pattern scan on libflutter.so's internal verify function would be the next step.");
    }
}

// ─── Main ───

function main() {
    log("=== Twinby mitmproxy unpinning ===");
    hookJavaLayer();
    hookNativeBoringSsl();
    log("All hooks attempted. Point the device's HTTP proxy at mitmproxy and use the app.");
}

setTimeout(main, 0);
