// @ts-nocheck
console.log("[*] Native RASP Hunter gestartet.");

// 1. Dateizugriffe (I/O) überwachen
// Wir hooken die C-Funktionen open() und openat() direkt im Linux-Kernel
const openPtr = Module.findExportByName("libc.so", "open");
const openatPtr = Module.findExportByName("libc.so", "openat");

function hookFileAccess(ptr, pathIdx) {
    if (!ptr) return;
    Interceptor.attach(ptr, {
        onEnter: function (args) {
            try {
                this.path = args[pathIdx].readUtf8String();
                if (!this.path) return;

                // Filtere das Android-Grundrauschen heraus. 
                // Wir suchen nur nach Pfaden, die typischerweise von RASPs gelesen werden.
                if (this.path.includes("/proc/") || 
                    this.path.includes("base.apk") || 
                    this.path.includes("frida") ||
                    this.path.includes("magisk") ||
                    this.path.includes("su")) {
                    
                    console.log("[RASP-SCAN] Dateizugriff erkannt: " + this.path);
                }
            } catch (e) {}
        }
    });
}

hookFileAccess(openPtr, 0);   // Signatur: int open(const char *pathname, int flags)
hookFileAccess(openatPtr, 1); // Signatur: int openat(int dirfd, const char *pathname, int flags)

// 2. Das Laden der RASP-Bibliothek abfangen
const dlopenPtr = Module.findExportByName(null, "android_dlopen_ext") || Module.findExportByName(null, "dlopen");
if (dlopenPtr) {
    Interceptor.attach(dlopenPtr, {
        onEnter: function (args) {
            try {
                this.libName = args[0].readUtf8String();
            } catch (e) {}
        },
        onLeave: function (retval) {
            if (this.libName && this.libName.includes("libdb0c.so")) {
                console.log("[!] RASP PROTEKTOR (libdb0c.so) IN DEN RAM GELADEN!");
                console.log("[*] Base Address: " + retval);
            }
        }
    });
}