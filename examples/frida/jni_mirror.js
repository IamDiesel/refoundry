// @ts-nocheck
try {
    send("[*] Native RASP Hunter & UNIVERSAL DLSYM-SPOOFER gestartet...");

    var libdl = Process.findModuleByName("libdl.so") || Process.findModuleByName("libc.so");
    var dlopenPtr = libdl.findExportByName("android_dlopen_ext") || libdl.findExportByName("dlopen");
    var dlsymPtr = libdl.findExportByName("dlsym");
    
    var rawDlopen = new NativeFunction(libdl.findExportByName("dlopen"), 'pointer', ['pointer', 'int']);
    var dummyPath = Memory.allocUtf8String("libc.so");
    var validDummyHandle = rawDlopen(dummyPath, 1); 

    // 1. Der Load-Blocker
    if (dlopenPtr) {
        Interceptor.attach(dlopenPtr, {
            onEnter: function (args) {
                try { this.libPath = args[0].readUtf8String(); } catch (e) {}
            },
            onLeave: function (retval) {
                if (!this.libPath) return;
                
                if (this.libPath.indexOf("libdb0c.so") !== -1 || this.libPath.indexOf("dexguard") !== -1) {
                    send("[🔥 LOAD-BLOCKER] RASP Lade-Versuch blockiert!");
                    retval.replace(validDummyHandle);
                }
            }
        });
    }

    // 2. Die universelle Dummy-Funktion für JNI
    // Sie akzeptiert bis zu 4 Parameter und gibt vorsichtshalber einen 64-bit Integer (0) zurück,
    // um Methoden wie "long read()" zu befriedigen.
    var fakeJniMethod = new NativeCallback(function(env, clazz, arg1, arg2) {
        send("[🔥 JNI-SPOOFER] Native RASP-Prüfung aus Java neutralisiert!");
        return 0; 
    }, 'int64', ['pointer', 'pointer', 'pointer', 'pointer']);

    // 3. Der Universal-DLSYM Spoofer
    if (dlsymPtr) {
        Interceptor.attach(dlsymPtr, {
            onEnter: function(args) {
                try { this.symName = args[1].readUtf8String(); } catch(e) {}
            },
            onLeave: function(retval) {
                // Wir fangen ALLES ab, was nach den verschleierten RASP-Methoden sucht!
                if (this.symName && (this.symName.indexOf("stackFrames") !== -1 || this.symName.indexOf("Java_o_") !== -1)) {
                    send("[🔥 DLSYM] Gebe Universal-Dummy für '" + this.symName + "' zurück!");
                    retval.replace(fakeJniMethod);
                }
            }
        });
    }

    send("[+] Universal-Spoofer scharfgestellt. Bereit für alles!");

} catch (e) {
    send("[FATAL SCRIPT ERROR] " + e.message);
}