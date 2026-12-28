#import <AppKit/AppKit.h>
#include <assert.h>
#include <poll.h>
#include <unistd.h>

// Whether this process has something on screen now. Only windows it owns itself count.
static BOOL Visible(pid_t pid) {
    NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly,kCGNullWindowID));
    for (NSDictionary *window in windows) {
        if ([window[(id)kCGWindowOwnerPID] intValue] == pid && [window[(id)kCGWindowAlpha] doubleValue] > 0) return YES;
    }
    return NO;
}

// Sample until stdin closes or the process ends. The owner may be using this Mac, so a change of front
// app, pointer or clipboard says nothing here. Only what the watched process itself does counts.
static int Watch(pid_t pid, BOOL shown) {
    NSRunningApplication *app = nil;
    int samples = 0;
    // In a run held to the background every other wait is stretched to a quarter of a second.
    dispatch_source_t tick = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER,0,DISPATCH_TIMER_STRICT,dispatch_get_main_queue());
    dispatch_source_set_event_handler(tick,^{ CFRunLoopStop(CFRunLoopGetMain()); });
    dispatch_source_set_timer(tick,DISPATCH_TIME_NOW,10*NSEC_PER_MSEC,NSEC_PER_MSEC);
    dispatch_resume(tick);
    for (; !kill(pid,0); samples++) {
        @autoreleasepool {
            const char *problem = NULL;
            // A session is not an application until it opens its first WebKit tab.
            if (!app) app = [NSRunningApplication runningApplicationWithProcessIdentifier:pid];
            if (app && app.active) problem = "active";
            else if (app && app.activationPolicy == NSApplicationActivationPolicyRegular) problem = "a regular application";
            else if (NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier == pid) problem = "frontmost";
            else if (NSWorkspace.sharedWorkspace.menuBarOwningApplication.processIdentifier == pid) problem = "in the menu bar";
            else if (!shown && Visible(pid)) problem = "showing a window";
            if (problem) {
                printf("Dormer was %s at sample %d\n",problem,samples);
                return 1;
            }
            // AppKit refreshes what it says about other applications from this run loop.
            CFRunLoopRunInMode(kCFRunLoopDefaultMode,1,false);
            struct pollfd input = {.fd = STDIN_FILENO, .events = POLLIN};
            char byte;
            if (poll(&input,1,0) > 0 && read(STDIN_FILENO,&byte,1) <= 0) break;
        }
    }
    printf("%d\n",samples);
    return 0;
}

// Independently sample activation, pointer location, on-screen windows and clipboard writes.
// background PID [visible] samples once. background PID watch [visible] samples about every 10 ms.
int main(int argc, char **argv) {
    @autoreleasepool {
        assert(argc >= 2 && argc <= 4);
        pid_t pid = atoi(argv[1]);
        if (argc > 2 && !strcmp(argv[2],"watch")) return Watch(pid,argc == 4);
        assert(argc < 4);
        NSRunningApplication *app = [NSRunningApplication runningApplicationWithProcessIdentifier:pid];
        assert(app && app.activationPolicy != NSApplicationActivationPolicyRegular);
        assert(!app.active && NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier != pid);
        assert(Visible(pid) == (argc == 3));
        NSPoint cursor = NSEvent.mouseLocation;
        printf("%d %.2f %.2f %ld\n",NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier,cursor.x,cursor.y,
               (long)NSPasteboard.generalPasteboard.changeCount);
    }
}
