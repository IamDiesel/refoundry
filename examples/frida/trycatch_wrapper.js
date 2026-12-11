// @ts-nocheck

try {
    // 1. Sichere Initialisierung des nativen Loggers
    const logPtr = Module.findExportByName("liblog.so", "__android_log_print");
    let androidLog = null;
    if (logPtr) {
        androidLog = new NativeFunction(logPtr, "int", ["int", "pointer", "pointer"]);
    }
    const tag = Memory.allocUtf8String("SAMPLE-FRIDA");

    // Dual-Logging: Sendet an GUI und nativen Logcat!
    function logToAll(msgString) {
        send(msgString); // send() ist Fridas interne API (viel robuster als console.log)
        if (androidLog) {
            try {
                let msg = Memory.allocUtf8String(msgString);
                androidLog(4, tag, msg); // 4 = INFO
            } catch (e) {}
        }
    }

    logToAll("[*] Native RASP Hunter erfolgreich initialisiert! Keine Abstürze.");

    // 2. I/O Überwachung
    const openPtr = Module.findExportByName("libc.so", "open");
    const openatPtr = Module.findExportByName("libc.so", "openat");

    function hookFileAccess(ptr, pathIdx, funcName) {
        if (!ptr) {
            logToAll("[!] Pointer für " + funcName + " nicht gefunden!");
            return;
        }
        Interceptor.attach(ptr, {
            onEnter: function (args) {
                try {
                    this.path = args[pathIdx].readUtf8String();
                    if (!this.path) return;

                    if (this.path.includes("/proc/") || 
                        this.path.includes("base.apk") || 
                        this.path.includes("frida") ||
                        this.path.includes("magisk") ||
                        this.path.includes("su")) {
                        
                        logToAll("[RASP-SCAN] " + this.path);
                    }
                } catch (e) {}
            }
        });
    }

    hookFileAccess(openPtr, 0, "open");   
    hookFileAccess(openatPtr, 1, "openat"); 

    // 3. Bibliotheken Lade-Überwachung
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
                    logToAll("[!] RASP PROTEKTOR GELADEN! Base: " + retval);
                }
            }
        });
    } else {
        logToAll("[!] dlopen Pointer nicht gefunden!");
    }

} catch (globalError) {
    // Wenn alles kaputt geht, fangen wir den Fehler hier ab!
    send("[FATAL SCRIPT ERROR] " + globalError.message + "\n" + globalError.stack);
}