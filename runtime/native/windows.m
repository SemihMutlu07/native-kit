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
    NSWindow *window = [[NSWindow alloc] initWithContentRect:rect styleMask:style backing:NSBackingStoreBuffered defer:NO];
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

Object Handoff(DMRTab *tab, BOOL show) {
    if (!tab.persistent) return Problem(@"policy",@"Handoff requires a persistent profile");
    // A media host window is not a presentation, and a host may have moved the view into its own hierarchy.
    BOOL embedded = tab.web.superview && tab.web.window != tab.window;
    if ((!tab.window || tab.mediaHost) && embedded) return Failure(@"Detach the embedded view first");
    BOOL shown = tab.window.visible && !tab.offscreen && !tab.mediaHost;
    if (tab.handoff != show || shown != show) {
        Present(tab,!show);
        tab.handoff = show;
        [tab event:show ? @"handoff.shown" : @"handoff.hidden" data:@{}];
    }
    return tab.status;
}
