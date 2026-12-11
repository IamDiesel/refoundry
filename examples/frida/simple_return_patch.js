// @ts-nocheck
try {
    send("[*] Frida 0001 Native RASP Hunter gestartet (Global Mode)...");

    // DER FIX: Wir zwingen den Compiler, das globale Frida-Objekt zu nehmen, 
    // anstatt sein internes Node.js 'module' zu verwenden!
    var FridaModule = globalThis.Module || global.Module;

    // 1. Dateizugriffe (I/O) überwachen
    var openPtr = FridaModule.findExportByName("libc.so", "open");
    var openatPtr = FridaModule.findExportByName("libc.so", "openat");

    function hookFileAccess(ptr, pathIdx, funcName) {
        if (!ptr) return;
        Interceptor.attach(ptr, {
            onEnter: function (args) {
                try {
                    var path = args[pathIdx].readUtf8String();
                    if (!path) return;

                    if (path.indexOf("/proc/") !== -1 || 
                        path.indexOf("base.apk") !== -1 || 
                        path.indexOf("frida") !== -1 ||
                        path.indexOf("magisk") !== -1 ||
                        path.indexOf("su") !== -1) {
                        
                        send("[RASP-SCAN] " + funcName + "() scannt: " + path);
                    }
                } catch (e) {}
            }
        });
    }

    hookFileAccess(openPtr, 0, "open");   
    hookFileAccess(openatPtr, 1, "openat"); 

    // 2. Das Laden der RASP-Bibliothek abfangen
    var dlopenPtr = FridaModule.findExportByName(null, "android_dlopen_ext") || FridaModule.findExportByName(null, "dlopen");
    if (dlopenPtr) {
        Interceptor.attach(dlopenPtr, {
            onEnter: function (args) {
                try {
                    this.libName = args[0].readUtf8String();
                } catch (e) {}
            },
            onLeave: function (retval) {
                if (this.libName && this.libName.indexOf("libdb0c.so") !== -1) {
                    send("[!] RASP PROTEKTOR (libdb0c.so) GELADEN! Base: " + retval);
                }
            }
        });
    }

    send("[+] Alle Hooks erfolgreich gesetzt! Warte auf RASP...");

} catch (e) {
    send("[FATAL SCRIPT ERROR] " + e.message);
}