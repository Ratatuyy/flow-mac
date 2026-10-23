"""Focus one player in a short-lived helper; keep Cocoa out of the server."""


def activate(pid):
    if not isinstance(pid, int) or not 0 < pid < 2**31:
        return False
    import ctypes
    pool = None
    try:
        ctypes.CDLL('/System/Library/Frameworks/AppKit.framework/AppKit')
        objc = ctypes.CDLL('/usr/lib/libobjc.A.dylib')
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        send = objc.objc_msgSend
        send.restype = ctypes.c_void_p
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        pool = send(objc.objc_getClass(b'NSAutoreleasePool'), objc.sel_registerName(b'new'))
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        app = send(objc.objc_getClass(b'NSRunningApplication'),
                   objc.sel_registerName(b'runningApplicationWithProcessIdentifier:'), pid)
        if not app:
            return False
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        send.restype = ctypes.c_bool
        return bool(send(app, objc.sel_registerName(b'activateWithOptions:'), 3))
    except (OSError, AttributeError):
        return False
    finally:
        if pool:
            send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            send.restype = None
            send(pool, objc.sel_registerName(b'drain'))


if __name__ == '__main__':
    import sys
    try:
        target = int(sys.argv[1])
    except (IndexError, ValueError):
        sys.exit(1)
    sys.exit(0 if activate(target) else 1)
