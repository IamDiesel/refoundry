// @ts-nocheck

setImmediate(function() {
    send("[*] Native RASP Hunter gestartet (Bulletproof Mode)...");

    try {
        // 1. Dateizugriffe (I/O) überwachen
        var openPtr = Module.findExportByName("libc.so", "open");
        var openatPtr = Module.findExportByName("libc.so", "openat");

        function hookFileAccess(ptr, pathIdx, funcName) {
            if (!ptr) return;
            Interceptor.attach(ptr, {
                onEnter: function (args) {
                    try {
                        var path = args[pathIdx].readUtf8String();
                        if (!path) return;

                        // Nutze indexOf statt includes (ES5 kompatibel - verhindert TypeError!)
                        if (path.indexOf("/proc/") !== -1 || 
                            path.indexOf("base.apk") !== -1 || 
                            path.indexOf("frida") !== -1 ||
                            path.indexOf("magisk") !== -1 ||
                            path.indexOf("su") !== -1) {
                            
                            // Send feuert die Nachricht direkt in dein Python Framework!
                            send("[RASP-SCAN] " + funcName + "() scannt: " + path);
                        }
                    } catch (e) {}
                }
            });
        }

        hookFileAccess(openPtr, 0, "open");   
        hookFileAccess(openatPtr, 1, "openat"); 

        // 2. Das Laden der RASP-Bibliothek abfangen
        var dlopenPtr = Module.findExportByName(null, "android_dlopen_ext") || Module.findExportByName(null, "dlopen");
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
});