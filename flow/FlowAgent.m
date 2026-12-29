// A native macOS entry point for the queue. No interpreter command line,
// script paths, user site packages or PYTHON* settings are accepted.
#include <Python.h>
#import <AppKit/AppKit.h>
#include <pwd.h>
#include <libproc.h>
#include <unistd.h>
#include "FlowBuild.h"

static void check(PyStatus status) {
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);
}

static int runFlow(const char *entry) {
    struct passwd *owner = getpwuid(getuid());
    if (!owner || geteuid() != getuid() || getuid() == 0) return 77;
    setenv("HOME", owner->pw_dir, 1);
    unsetenv("FLOW_HOME");
    unsetenv("__PYVENV_LAUNCHER__");

    // launchd can start us in the C locale. Set this before decoding
    // paths, loading translated resources or spawning child processes.
    PyPreConfig preconfig;
    PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;
    check(Py_PreInitialize(&preconfig));

    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.site_import = 0;
    config.write_bytecode = 0;
    config.install_signal_handlers = 1;
    check(PyConfig_SetBytesString(&config, &config.program_name, FLOW_PYTHON));
    check(PyConfig_SetBytesString(&config, &config.executable, FLOW_PYTHON));
    check(PyConfig_SetBytesString(&config, &config.home, FLOW_BASE));
    check(Py_InitializeFromConfig(&config));
    PyConfig_Clear(&config);

    // The virtual environment is pinned at install time. Keep sys.executable
    // pointing to its interpreter for Flow's existing isolated child tools.
    PyObject *prefix = PyUnicode_DecodeFSDefault(FLOW_ENV);
    PyObject *packages = PyUnicode_DecodeFSDefault(FLOW_PACKAGES);
    if (!prefix || !packages || PySys_SetObject("prefix", prefix) ||
        PySys_SetObject("exec_prefix", prefix) ||
        PyList_Append(PySys_GetObject("path"), packages)) {
        PyErr_Print();
        return 70;
    }
    Py_DECREF(prefix);
    Py_DECREF(packages);
    int error = PyRun_SimpleString(entry);
    return Py_FinalizeEx() < 0 || error ? 1 : 0;
}

int main(int argc, const char *argv[]) {
    if (argc == 2 && strcmp(argv[1], "--check") == 0) {
        return runFlow("import flow, sys\n"
                       "import flow.worker, flow.menubar, flow.menu_ui\n"
                       "assert sys.flags.isolated and sys.flags.no_site\n"
                       "from flow.help_view import topics\n"
                       "assert sys.flags.utf8_mode and list(topics())\n"
                       "print(flow.__version__)\n");
    }
    @autoreleasepool {
        NSString *launcher = [NSHomeDirectory() stringByAppendingPathComponent:@".local/bin/flow"];
        if (![[launcher stringByResolvingSymlinksInPath] isEqualToString:@FLOW_ENV "/bin/flow"]) return 78;
    }
    if (argc == 2) {
        if (strcmp(argv[1], "--choose-chrome-folder") == 0)
            return runFlow("from flow.chrome_access import helper\nraise SystemExit(helper(choose=True))\n");
        if (strcmp(argv[1], "--check-chrome-folder") == 0)
            return runFlow("from flow.chrome_access import helper\nraise SystemExit(helper(choose=False))\n");
        if (strcmp(argv[1], "--worker") == 0)
            return runFlow("from flow.worker import worker\nworker()\n");
        if (strcmp(argv[1], "--menu") == 0)
            return runFlow("from flow.menubar import main\nmain()\n");
        if (strcmp(argv[1], "--workspace") == 0 || strcmp(argv[1], "--prepare") == 0) {
            // Only the installed menu may supply the private UI protocol.
            char parent[PROC_PIDPATHINFO_MAXSIZE];
            if (proc_pidpath(getppid(), parent, sizeof(parent)) <= 0 ||
                strcmp(parent, FLOW_ENV "/bin/FlowMenu") != 0) return 77;
            return runFlow(strcmp(argv[1], "--prepare") == 0
                ? "import asyncio, sys\nsys.argv = ['flow', '--prepare']\nfrom flow.menu_ui import main\nasyncio.run(main())\n"
                : "import asyncio\nfrom flow.menu_ui import main\nasyncio.run(main())\n");
        }
    }
    if (argc != 1) return 64;
    if (runFlow("from flow.mac_agent import open_from_finder\nopen_from_finder()\n") == 0) return 0;
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        [NSApp activateIgnoringOtherApps:YES];
        NSAlert *alert = [NSAlert new];
        BOOL ru = [[NSLocale.preferredLanguages firstObject] hasPrefix:@"ru"];
        alert.messageText = @"Flow";
        alert.informativeText = ru
            ? @"Не удалось открыть Flow. Введите flow в Терминале для диагностики."
            : @"Could not open Flow. Type flow in Terminal for diagnostics.";
        [alert runModal];
    }
    return 0;
}
