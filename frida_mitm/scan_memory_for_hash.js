/*
 * One-shot memory scan: given the 32-byte "hash" field extracted from a just-
 * captured twpd (via mitmproxy), scans the ENTIRE live Twinby process memory
 * for other occurrences of those same bytes. If the computing code kept the
 * input/intermediate value around (not yet GC'd), we might find it next to
 * something revealing (a class header, a Dart object, the actual video hash
 * it was derived from, etc) - a different angle than tracing the write itself.
 *
 * Usage: edit HASH_HEX below with the 32-byte hex string, then run.
 */

const HASH_HEX = "5633930dd539b81d4c5abc99bab569d6999adb5b4d41106c583c7f23ac01a82a".slice(0, 64); // 64 hex chars = 32 bytes

function hexToBytes(hex) {
    const out = [];
    for (let i = 0; i < hex.length; i += 2) out.push(parseInt(hex.substr(i, 2), 16));
    return out;
}

function main() {
    const bytes = hexToBytes(HASH_HEX);
    const pattern = bytes.map(b => ("0" + b.toString(16)).slice(-2)).join(" ");
    console.log("[memscan] searching for pattern: " + pattern);

    let hits = 0;
    const ranges = Process.enumerateRanges("r--").concat(Process.enumerateRanges("rw-"));
    for (const r of ranges) {
        try {
            const matches = Memory.scanSync(r.base, r.size, pattern);
            for (const m of matches) {
                hits++;
                const sym = DebugSymbol.fromAddress(m.address);
                console.log("[memscan] hit #" + hits + " at " + m.address + " in range " + r.base + "-" + r.base.add(r.size) +
                    " prot=" + r.protection + " module=" + (sym.moduleName || "?") + " " + sym);
                try {
                    const before = m.address.sub(32).readByteArray(32);
                    const after = m.address.add(32).readByteArray(64);
                    console.log("    before(32B): " + Array.from(new Uint8Array(before)).map(b => ("0" + b.toString(16)).slice(-2)).join(""));
                    console.log("    after(64B): " + Array.from(new Uint8Array(after)).map(b => ("0" + b.toString(16)).slice(-2)).join(""));
                } catch (e) {
                    console.log("    (context unreadable: " + e + ")");
                }
            }
        } catch (e) {
            // some ranges aren't scannable, ignore
        }
    }
    console.log("[memscan] done, total hits: " + hits);
}

main();
