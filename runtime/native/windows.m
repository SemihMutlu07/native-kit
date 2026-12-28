#import "tab.h"

void Present(DMRTab *tab, BOOL offscreen) {
    NSRect rect = tab.web.bounds;
    [tab.web removeFromSuperview];
    [tab.window orderOut:nil];
    [tab.window close];
    tab.offscreen = offscreen;
    tab.mediaHost = NO;
    NSWindowStyleMask style = offscreen ? NSWindowStyleMaskBorderless :
        NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable;
    NSWindow *window = [[DMRTabWindow alloc] initWithContentRect:rect styleMask:style backing:NSBackingStoreBuffered defer:NO];
    tab.window = window;
    window.releasedWhenClosed = NO;
    window.animationBehavior = NSWindowAnimationBehaviorNone;
    window.excludedFromWindowsMenu = YES;
    window.contentView = tab.web;
    if (offscreen) {
        window.alphaValue = 0;
        window.hasShadow = NO;
        window.ignoresMouseEvents = YES;
        window.collectionBehavior = NSWindowCollectionBehaviorTransient | NSWindowCollectionBehaviorIgnoresCycle;
        [window orderBack:nil];
    } else {
        window.title = @"Dormer";
        [window center];
        [window orderFront:nil];
    }
}

static void SetHandoff(DMRTab *tab, BOOL show, NSString *event) {
    Present(tab,!show);
    tab.window.delegate = show ? tab : nil;
    tab.handoff = show;
    [tab event:event data:@{}];
}

@implementation DMRTab (Windows)
// A person pressed the close button. The view goes to the background instead of away with its window.
- (BOOL)windowShouldClose:(NSWindow *)window {
    // Not from inside the window's own event.
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self.handoff && self.window == window) SetHandoff(self,NO,@"handoff.closed");
    });
    return NO;
}
@end

Object Handoff(DMRTab *tab, BOOL show) {
    if (!tab.persistent) return Problem(@"policy",@"Handoff requires a persistent profile");
    // A media host window is not a presentation, and a host may have moved the view into its own hierarchy.
    BOOL embedded = tab.web.superview && tab.web.window != tab.window;
    if ((!tab.window || tab.mediaHost) && embedded) return Failure(@"Detach the embedded view first");
    BOOL shown = tab.window.visible && !tab.offscreen && !tab.mediaHost;
    if (tab.handoff != show || shown != show) SetHandoff(tab,show,show ? @"handoff.shown" : @"handoff.hidden");
    return tab.status;
}
