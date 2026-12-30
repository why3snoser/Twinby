/*
 * Dynamic data-flow trace: hooks libc memcpy/memmove globally and scans every
 * copied buffer for the twpd mini-header signature (be16(36) + be16(1) =
 * 00 24 00 01 00 01). When found, prints a backtrace so we can see exactly
 * which function (even unnamed, in libapp.so/libflutter.so) wrote it -
 * without needing to statically understand the algorithm at all.
 *
 * Usage: trigger a real liveness recording+submit immediately after this
 * attaches, while it's live. Short-lived on purpose (perf cost of scanning
 * every memcpy call).
 */

const SIG = [0x00, 0x24, 0x00, 0x01, 0x00, 0x01];

function scanAndReport(dstPtr, len, tag) {
    // real twpd blobs were always 59..187 bytes (total = 59 + random padding up to 128);
    // narrowing to this band kills both the overhead and the false positives we saw
    // from unrelated ~2.5KB camera metadata buffers coincidentally matching the signature.
    if (len < 55 || len > 200) return;
    try {
        const n = Math.min(len, 8192);
        const buf = dstPtr.readByteArray(n);
        const view = new Uint8Array(buf);
        for (let i = 0; i + 6 <= view.length; i++) {
            let ok = true;
            for (let j = 0; j < 6; j++) {
                if (view[i + j] !== SIG[j]) { ok = false; break; }
            }
            if (ok) {
                console.log("=== [scan] " + tag + " MATCH at " + dstPtr.add(i) + " (copy len=" + len + ") ===");
                const bt = Thread.backtrace(this.context, Backtracer.ACCURATE)
                    .map(DebugSymbol.fromAddress);
                bt.forEach(s => console.log("    " + s));
                console.log("=== end match ===");
                return;
            }
        }
    } catch (e) {
        // unreadable memory, ignore
    }
}

function hook(name) {
    const ptr = Module.findGlobalExportByName(name);
    if (!ptr) {
        console.log("[scan] " + name + " export not found");
        return;
    }
    Interceptor.attach(ptr, {
        onEnter(args) {
            this.dst = args[0];
            this.len = args[2] ? args[2].toInt32() : 0;
        },
        onLeave(retval) {
            scanAndReport.call(this, this.dst, this.len, name);
        }
    });
    console.log("[scan] hooked " + name + " at " + ptr);
}

hook("memcpy");
hook("memmove");
console.log("[scan] ready - trigger a real liveness recording+submit now");
