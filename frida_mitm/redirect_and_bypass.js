/*
 * Combined Flutter TLS-bypass + socket redirect, for this specific Twinby build.
 * Does two things inside the already-running com.twinby process, no iptables/ProxyDroid needed:
 *
 * 1. Patches ssl_verify_peer_cert (BoringSSL, inside libflutter.so) to always report success.
 *    Offset 0x7fc029 was CONFIRMED on this exact build by the TheDauntless/disable-flutter-tls-v1
 *    codeshare script (ran twice, same offset both times) — not guessed.
 *
 * 2. Hooks libc's connect() and rewrites any outgoing TCP connection to port 443 so it goes to
 *    your mitmproxy instead (192.168.0.109:8080) — bypassing the need for ProxyDroid/iptables,
 *    which were confirmed NOT working on this BlueStacks image (empty iptables -t nat -L -n).
 *
 * EDIT MITM_HOST / MITM_PORT below if your mitmproxy machine's LAN IP or port differ.
 *
 * Usage:
 *   frida -U -p <PID> -l redirect_and_bypass.js
 */

const MITM_HOST = "192.168.0.109"; // real LAN IP of the host, confirmed via adb/ipconfig earlier (10.0.2.2 doesn't apply to BlueStacks)
const MITM_PORT = 8080;
const VERIFY_OFFSET = 0x7fc029; // confirmed on this build via disable-flutter-tls-v1

function ipToBytes(ip) {
    return ip.split(".").map(n => parseInt(n, 10));
}

function patchVerify() {
    const mod = Process.findModuleByName("libflutter.so");
    if (!mod) {
        console.log("[-] libflutter.so not loaded yet, retrying...");
        setTimeout(patchVerify, 500);
        return;
    }
    try {
        const addr = mod.base.add(VERIFY_OFFSET);
        Interceptor.replace(addr, new NativeCallback(() => 0, 'int', ['pointer', 'pointer']));
        console.log("[+] ssl_verify_peer_cert patched at " + addr + " (base " + mod.base + " + 0x7fc029)");
    } catch (e) {
        console.log("[-] Failed to patch ssl_verify_peer_cert: " + e);
    }
}

function hookConnect() {
    const connectPtr = Module.findGlobalExportByName("connect");
    if (!connectPtr) {
        console.log("[-] connect() export not found");
        return;
    }
    const mitmBytes = ipToBytes(MITM_HOST);
    const portBytes = [(MITM_PORT >> 8) & 0xff, MITM_PORT & 0xff]; // network byte order

    Interceptor.attach(connectPtr, {
        onEnter: function (args) {
            try {
                const sockaddr = args[1];
                const family = sockaddr.add(0).readU16(); // little-endian host order read; AF_INET = 2
                if ((family & 0xff) !== 2) return; // only touch AF_INET

                const origPortBE = sockaddr.add(2).readU16(); // already network byte order in memory
                const portHost = ((origPortBE & 0xff) << 8) | ((origPortBE >> 8) & 0xff);
                const a = sockaddr.add(4).readU8();
                const b = sockaddr.add(5).readU8();
                const c = sockaddr.add(6).readU8();
                const d = sockaddr.add(7).readU8();
                const origIp = a + "." + b + "." + c + "." + d;

                if (portHost !== 443) return; // only redirect HTTPS

                // Don't re-redirect connections already going to mitmproxy itself (avoid loops
                // if this process also runs any local check against MITM_HOST).
                if (origIp === MITM_HOST) return;

                sockaddr.add(2).writeU8(portBytes[0]);
                sockaddr.add(3).writeU8(portBytes[1]);
                sockaddr.add(4).writeU8(mitmBytes[0]);
                sockaddr.add(5).writeU8(mitmBytes[1]);
                sockaddr.add(6).writeU8(mitmBytes[2]);
                sockaddr.add(7).writeU8(mitmBytes[3]);

                console.log("[+] connect() redirected " + origIp + ":443 -> " + MITM_HOST + ":" + MITM_PORT);

                if (origIp === "158.160.248.102") {
                    // twinby.ru's own server IP: dump the call stack leading here, for free,
                    // before resorting to full Stalker tracing - might already narrow down
                    // which code region in libapp.so initiates the liveness upload.
                    try {
                        const bt = Thread.backtrace(this.context, Backtracer.ACCURATE)
                            .map(DebugSymbol.fromAddress);
                        console.log("[trace] backtrace at connect() to twinby.ru:");
                        bt.forEach(s => console.log("    " + s));
                    } catch (e) {
                        console.log("[trace] backtrace failed: " + e);
                    }
                }
            } catch (e) {
                console.log("[-] connect() hook error: " + e);
            }
        }
    });
    console.log("[+] connect() hook installed");
}

patchVerify();
hookConnect();
