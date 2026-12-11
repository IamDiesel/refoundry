// @ts-nocheck
send("[TRACE] Skript gestartet. Beginne Diagnose...");

try {
    send("[TRACE] Schritt 1: Hole echtes Frida-Module-Objekt...");
    // Der (1, eval) Trick zwingt die JS-Engine, den globalen Scope zu nutzen.
    // Das verhindert, dass der Node-Compiler sein eigenes "module" reinschmuggelt.
    var realModule = (1, eval)('Module');
    send("[TRACE] Schritt 1 ERFOLGREICH. realModule Typ: " + typeof realModule);

    send("[TRACE] Schritt 2: Suche openPtr in libc.so...");
    var openPtr = realModule.findExportByName("libc.so", "open");
    send("[TRACE] Schritt 2 ERFOLGREICH. openPtr: " + openPtr);

    send("[TRACE] Schritt 3: Suche openatPtr in libc.so...");
    var openatPtr = realModule.findExportByName("libc.so", "openat");
    send("[TRACE] Schritt 3 ERFOLGREICH. openatPtr: " + openatPtr);

    // Hilfsfunktion deklarieren
    function hookFileAccess(ptr, pathIdx, funcName) {
        send("[TRACE] Setze Hook für " + funcName + "...");
        if (!ptr) {
            send("[TRACE] " + funcName + " Pointer ist null. Überspringe.");
            return;
        }
        Interceptor.attach(ptr, {
            onEnter: function (args) {
                try {
                    var path = args[pathIdx].readUtf8String();
                    if (!path) return;
                    if (path.indexOf("/proc/") !== -1 || 
                        path.indexOf("base.apk") !== -1 || 
                        path.indexOf("frida") !== -1 ||
                        path.indexOf("libdb0c") !== -1) {
                        send("[RASP-SCAN] " + funcName + "() liest: " + path);
                    }
                } catch (e) {}
            }
        });
        send("[TRACE] Hook für " + funcName + " erfolgreich gesetzt.");
    }

    send("[TRACE] Schritt 4: Führe Hook für open() aus...");
    hookFileAccess(openPtr, 0, "open");

    send("[TRACE] Schritt 5: Führe Hook für openat() aus...");
    hookFileAccess(openatPtr, 1, "openat");

    send("[TRACE] Schritt 6: Suche dlopen() Pointer...");
    var dlopenPtr = realModule.findExportByName(null, "android_dlopen_ext") || realModule.findExportByName(null, "dlopen");
    send("[TRACE] Schritt 6 ERFOLGREICH. dlopenPtr: " + dlopenPtr);

    if (dlopenPtr) {
        send("[TRACE] Schritt 7: Setze dlopen() Hook...");
        Interceptor.attach(dlopenPtr, {
            onEnter: function (args) {
                try { this.libName = args[0].readUtf8String(); } catch (e) {}
            },
            onLeave: function (retval) {
                if (this.libName && this.libName.indexOf("libdb0c.so") !== -1) {
                    send("[!] RASP PROTEKTOR (libdb0c.so) GELADEN! Base: " + retval);
                }
            }
        });
        send("[TRACE] Schritt 7 ERFOLGREICH.");
    }

    send("[+] DIAGNOSE BEENDET: Alle Hooks erfolgreich gesetzt! Warte auf RASP...");

} catch (e) {
    // Falls etwas crasht, senden wir den Stacktrace mit!
    send("[FATAL SCRIPT ERROR] " + e.name + ": " + e.message + "\n" + e.stack);
}