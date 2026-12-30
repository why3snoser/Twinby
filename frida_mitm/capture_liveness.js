/*
 * capture_liveness.js — dumps the raw plaintext HTTP request body that
 * Twinby sends to /api/photo/liveness/v2 (headers + multipart + mp4,
 * exactly like v2.bin), by hooking libc write()/writev() BEFORE TLS
 * encrypts it. No proxy/CA needed - this reads the plaintext straight out
 * of the process.
 *
 * Usage:
 *   frida -U -n Twinby -l capture_liveness.js
 *
 * Then trigger a liveness attempt in the app. Captured files are saved
 * under the app's own files dir (printed at startup) as
 * liveness_req_<timestamp>.bin - pull with:
 *   adb shell run-as com.twinby ... (or, if rooted) adb pull as root.
 */

"use strict";

let appFilesDir = null;

function getAppFilesDir() {
    if (appFilesDir !== null) return appFilesDir;
    try {
        const ActivityThread = Java.use("android.app.ActivityThread");
        const app = ActivityThread.currentApplication();
        const context = app.getApplicationContext();
        appFilesDir = context.getFilesDir().getAbsolutePath();
    } catch (e) {
        appFilesDir = "/data/local/tmp";
    }
    console.log("[*] Saving captures to: " + appFilesDir);
    return appFilesDir;
}

function saveBin(tag, bytes) {
    const dir = getAppFilesDir();
    const path = dir + "/" + tag + "_" + Date.now() + ".bin";
    try {
        const f = new File(path, "wb");
        f.write(bytes);
        f.flush();
        f.close();
        console.log("[+] Saved " + bytes.byteLength + " bytes -> " + path);
    } catch (e) {
        console.log("[!] saveBin failed: " + e);
    }
}

function containsBytes(haystack, needle) {
    for (let i = 0; i <= haystack.length - needle.length; i++) {
        let ok = true;
        for (let j = 0; j < needle.length; j++) {
            if (haystack[i + j] !== needle[j]) { ok = false; break; }
        }
        if (ok) return true;
    }
    return false;
}

function needleBytes(s) {
    const out = [];
    for (let i = 0; i < s.length; i++) out.push(s.charCodeAt(i));
    return out;
}
const BOUNDARY_NEEDLE = needleBytes("dart-http-boundary");
const LIVENESS_NEEDLE = needleBytes("liveness");

function hookWrite() {
    let addr = null;
    try {
        addr = Module.findGlobalExportByName ? Module.findGlobalExportByName("write")
             : Module.findExportByName(null, "write");
    } catch (e) {}
    if (!addr) { try { addr = Module.findExportByName("libc.so", "write"); } catch (e) {} }
    if (!addr) { console.log("[!] write() not found"); return; }

    console.log("[*] Hooking write() at " + addr);
    let total = 0, flagged = 0;

    Interceptor.attach(addr, {
        onEnter: function (args) {
            try {
                total++;
                const count = args[2].toInt32();
                if (count < 200 || count > 50 * 1024 * 1024) return;
                const bufPtr = args[1];
                if (bufPtr.isNull()) return;

                const headLen = Math.min(count, 4096);
                const head = new Uint8Array(bufPtr.readByteArray(headLen));

                const hasBoundary = containsBytes(head, BOUNDARY_NEEDLE);
                if (!hasBoundary) return;

                flagged++;
                console.log("\n[CAPTURE] write() fd=" + args[0].toInt32() + " count=" + count + " (multipart boundary found)");
                const full = bufPtr.readByteArray(count);
                saveBin("liveness_req", full);
            } catch (e) {
                // stay quiet, this fires a lot
            }
        }
    });

    setInterval(function () {
        console.log("[*] write() calls: " + total + ", captured: " + flagged);
    }, 5000);
}

function hookWritev() {
    let addr = null;
    try {
        addr = Module.findGlobalExportByName ? Module.findGlobalExportByName("writev")
             : Module.findExportByName(null, "writev");
    } catch (e) {}
    if (!addr) { try { addr = Module.findExportByName("libc.so", "writev"); } catch (e) {} }
    if (!addr) { console.log("[!] writev() not found"); return; }

    console.log("[*] Hooking writev() at " + addr);

    Interceptor.attach(addr, {
        onEnter: function (args) {
            try {
                const iovcnt = args[2].toInt32();
                if (iovcnt <= 0 || iovcnt > 64) return;
                const iovPtr = args[1];

                // Concatenate all iovec segments so a boundary/header split
                // across entries still gets detected and saved whole.
                const parts = [];
                let totalLen = 0;
                for (let i = 0; i < iovcnt; i++) {
                    const entry = iovPtr.add(i * 16);
                    const base = entry.readPointer();
                    const len = entry.add(8).readU64().toNumber();
                    if (base.isNull() || len <= 0 || len > 20 * 1024 * 1024) continue;
                    parts.push({ base: base, len: len });
                    totalLen += len;
                }
                if (totalLen < 200 || totalLen > 50 * 1024 * 1024) return;

                // Cheap check: scan first segment's head only, to avoid
                // reading everything on every single writev() call.
                const first = parts[0];
                if (!first) return;
                const headLen = Math.min(first.len, 4096);
                const head = new Uint8Array(first.base.readByteArray(headLen));
                if (!containsBytes(head, BOUNDARY_NEEDLE)) return;

                console.log("\n[CAPTURE] writev() fd=" + args[0].toInt32() + " iovcnt=" + iovcnt + " total=" + totalLen);
                const chunks = [];
                for (const p of parts) {
                    chunks.push(new Uint8Array(p.base.readByteArray(p.len)));
                }
                const merged = new Uint8Array(totalLen);
                let off = 0;
                for (const c of chunks) { merged.set(c, off); off += c.length; }
                saveBin("liveness_req_writev", merged.buffer);
            } catch (e) {}
        }
    });
}

function findExport(name) {
    let addr = null;
    try {
        addr = Module.findGlobalExportByName ? Module.findGlobalExportByName(name)
             : Module.findExportByName(null, name);
    } catch (e) {}
    if (!addr) { try { addr = Module.findExportByName("libc.so", name); } catch (e) {} }
    return addr;
}

// send(int sockfd, const void *buf, size_t len, int flags)
function hookSend() {
    const addr = findExport("send");
    if (!addr) { console.log("[!] send() not found"); return; }
    console.log("[*] Hooking send() at " + addr);

    Interceptor.attach(addr, {
        onEnter: function (args) {
            try {
                const len = args[2].toInt32();
                if (len < 200 || len > 50 * 1024 * 1024) return;
                const bufPtr = args[1];
                if (bufPtr.isNull()) return;
                const headLen = Math.min(len, 4096);
                const head = new Uint8Array(bufPtr.readByteArray(headLen));
                if (!containsBytes(head, BOUNDARY_NEEDLE)) return;
                console.log("\n[CAPTURE] send() fd=" + args[0].toInt32() + " len=" + len);
                saveBin("liveness_req_send", bufPtr.readByteArray(len));
            } catch (e) {}
        }
    });
}

// sendto(int sockfd, const void *buf, size_t len, int flags, ...)
function hookSendto() {
    const addr = findExport("sendto");
    if (!addr) { console.log("[!] sendto() not found"); return; }
    console.log("[*] Hooking sendto() at " + addr);

    Interceptor.attach(addr, {
        onEnter: function (args) {
            try {
                const len = args[2].toInt32();
                if (len < 200 || len > 50 * 1024 * 1024) return;
                const bufPtr = args[1];
                if (bufPtr.isNull()) return;
                const headLen = Math.min(len, 4096);
                const head = new Uint8Array(bufPtr.readByteArray(headLen));
                if (!containsBytes(head, BOUNDARY_NEEDLE)) return;
                console.log("\n[CAPTURE] sendto() fd=" + args[0].toInt32() + " len=" + len);
                saveBin("liveness_req_sendto", bufPtr.readByteArray(len));
            } catch (e) {}
        }
    });
}

// sendmsg(int sockfd, const struct msghdr *msg, int flags)
// struct msghdr { void *msg_name; socklen_t msg_namelen; struct iovec *msg_iov;
//                 size_t msg_iovlen; void *msg_control; size_t msg_controllen; int msg_flags; }
// On x86_64 that's: name(8) namelen(4,+4 pad) iov(8) iovlen(8) control(8) controllen(8) flags(4,+4 pad)
function hookSendmsg() {
    const addr = findExport("sendmsg");
    if (!addr) { console.log("[!] sendmsg() not found"); return; }
    console.log("[*] Hooking sendmsg() at " + addr);

    Interceptor.attach(addr, {
        onEnter: function (args) {
            try {
                const msg = args[1];
                if (msg.isNull()) return;
                const iovPtr = msg.add(16).readPointer();   // msg_iov
                const iovlen = msg.add(24).readU64().toNumber(); // msg_iovlen
                if (iovPtr.isNull() || iovlen <= 0 || iovlen > 64) return;

                const parts = [];
                let totalLen = 0;
                for (let i = 0; i < iovlen; i++) {
                    const entry = iovPtr.add(i * 16);
                    const base = entry.readPointer();
                    const len = entry.add(8).readU64().toNumber();
                    if (base.isNull() || len <= 0 || len > 20 * 1024 * 1024) continue;
                    parts.push({ base: base, len: len });
                    totalLen += len;
                }
                if (totalLen < 200 || totalLen > 50 * 1024 * 1024) return;

                const first = parts[0];
                if (!first) return;
                const headLen = Math.min(first.len, 4096);
                const head = new Uint8Array(first.base.readByteArray(headLen));
                if (!containsBytes(head, BOUNDARY_NEEDLE)) return;

                console.log("\n[CAPTURE] sendmsg() fd=" + args[0].toInt32() + " iovlen=" + iovlen + " total=" + totalLen);
                const merged = new Uint8Array(totalLen);
                let off = 0;
                for (const p of parts) {
                    merged.set(new Uint8Array(p.base.readByteArray(p.len)), off);
                    off += p.len;
                }
                saveBin("liveness_req_sendmsg", merged.buffer);
            } catch (e) {}
        }
    });
}

function main() {
    console.log("=== Twinby liveness request capture ===");
    Java.perform(function () { getAppFilesDir(); });
    hookWrite();
    hookWritev();
    hookSend();
    hookSendto();
    hookSendmsg();
    console.log("=== Hooks installed. Trigger a liveness attempt in the app now. ===");
}

setTimeout(main, 0);
