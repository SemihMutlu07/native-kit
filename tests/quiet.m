#import <AppKit/AppKit.h>
#import <objc/runtime.h>

// Loaded into a Dormer session by tests/quiet.py. The session gets a clipboard of the test's own in place
// of the real one, so no test reads, writes or loses what the owner copied. Writes a line to DORMER_TEST_LOG
// for each thing an outside probe cannot see: a change of that clipboard, use of
// the one a session keeps for its pages, a key window and a child window.
static void Note(const char *line) {
    FILE *log = fopen(getenv("DORMER_TEST_LOG"),"a");
    if (!log) abort();
    fprintf(log,"%s\n",line);
    fclose(log);
}

__attribute__((constructor)) static void Begin(void) {
    if (!getenv("DORMER_TEST_LOG")) return;
    @autoreleasepool {
        __block NSPasteboard *kept = nil;
        NSPasteboard *board = [NSPasteboard pasteboardWithUniqueName];
        [board setString:@"copied by the owner" forType:NSPasteboardTypeString];
        Method named = class_getClassMethod(NSPasteboard.class,@selector(pasteboardWithName:));
        NSPasteboard *(*lookup)(id, SEL, NSString *) = (void *)method_getImplementation(named);
        method_setImplementation(named,imp_implementationWithBlock(^(id type, NSString *name) {
            if ([name isEqual:NSPasteboardNameGeneral]) return board;
            NSPasteboard *other = lookup(type,@selector(pasteboardWithName:),name);
            // The clipboard a session keeps for its pages. Its use says that WebKit still asks here.
            if ([name hasSuffix:NSPasteboardNameGeneral]) {
                if (!kept) Note("session clipboard asked for");
                kept = other;
            }
            return other;
        }));
        method_setImplementation(class_getClassMethod(NSPasteboard.class,@selector(generalPasteboard)),
            imp_implementationWithBlock(^(id type) { (void)type; return board; }));
        // What AppKit says of a hidden window that the owner's windows cover. A tab has to work regardless.
        class_replaceMethod(NSWindow.class,@selector(occlusionState),imp_implementationWithBlock(^NSUInteger(NSWindow *window) {
            return window.alphaValue > 0 ? NSWindowOcclusionStateVisible : 0;
        }),"Q@:");
        [NSNotificationCenter.defaultCenter addObserverForName:NSWindowDidBecomeKeyNotification object:nil queue:nil
            usingBlock:^(NSNotification *note) { (void)note; Note("key window"); }];
        Method attach = class_getInstanceMethod(NSWindow.class,@selector(addChildWindow:ordered:));
        void (*add)(id, SEL, NSWindow *, NSWindowOrderingMode) = (void *)method_getImplementation(attach);
        method_setImplementation(attach,imp_implementationWithBlock(^(id window, NSWindow *child, NSWindowOrderingMode place) {
            // A menu has windows inside its own. Whether one shows is for the outside probe.
            if ([window isKindOfClass:NSClassFromString(@"DMRTabWindow")]) Note("child window");
            add(window,@selector(addChildWindow:ordered:),child,place);
        }));
        __block NSInteger count = board.changeCount, keptCount = 0;
        [NSThread detachNewThreadWithBlock:^{
            for (;; usleep(5000)) @autoreleasepool {
                NSPasteboard *own = kept;
                if (own && own.changeCount != keptCount) {
                    keptCount = own.changeCount;
                    Note("session clipboard changed");
                }
                if (board.changeCount == count) continue;
                count = board.changeCount;
                Note("clipboard changed");
            }
        }];
        atexit_b(^{ [board releaseGlobally]; });
    }
}
