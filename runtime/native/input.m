#import "tab.h"

// The key and modifiers an action names, checked before the page sees anything.
static Object Chord(Object args) {
    NSDictionary *keys = @{@"Enter":@[@36,@"\r"], @"Tab":@[@48,@"\t"], @"Escape":@[@53,@"\033"],
        @"ArrowLeft":@[@123,@"\uf702"], @"ArrowRight":@[@124,@"\uf703"],
        @"ArrowUp":@[@126,@"\uf700"], @"ArrowDown":@[@125,@"\uf701"], @"Space":@[@49,@" "]};
    NSArray *key = keys[args[@"key"]];
    if (!key) return Failure(@"Unknown key");
    NSDictionary *masks = @{@"Shift":@(NSEventModifierFlagShift), @"Control":@(NSEventModifierFlagControl),
        @"Option":@(NSEventModifierFlagOption), @"Command":@(NSEventModifierFlagCommand)};
    NSEventModifierFlags flags = 0;
    for (NSString *name in [args[@"modifiers"] componentsSeparatedByString:@"+"]) {
        if (!masks[name]) return Failure(@"Unknown modifier");
        flags |= [masks[name] unsignedLongLongValue];
    }
    return @{@"code":key[0],@"text":key[1],@"flags":@(flags)};
}

static Object Key(DMRTab *tab, Object chord) {
    NSString *text = chord[@"text"];
    [tab.window makeFirstResponder:tab.web];
    for (NSUInteger i=0; i<2; i++) {
        NSEvent *event = [NSEvent keyEventWithType:i ? NSEventTypeKeyUp : NSEventTypeKeyDown location:NSZeroPoint
            modifierFlags:[chord[@"flags"] unsignedLongLongValue] timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:tab.window.windowNumber
            context:nil characters:text charactersIgnoringModifiers:text isARepeat:NO keyCode:[chord[@"code"] unsignedShortValue]];
        if (i) [tab.web keyUp:event];
        else [tab.web keyDown:event];
    }
    return @{@"value":@YES,@"dispatch":@"responder"};
}

static Object Pointer(DMRTab *tab, Object args, Object point) {
    NSString *action = args[@"action"];
    NSPoint p = NSMakePoint([point[@"x"] doubleValue],[point[@"y"] doubleValue]);
    if (!tab.web.isFlipped) p.y = NSHeight(tab.web.bounds)-p.y;
    if (!NSPointInRect(p,tab.web.bounds)) return Outcome(Failure(@"Target outside viewport"),@"rejected");
    NSPoint location = [tab.web convertPoint:p toView:nil];
    if ([action isEqual:@"scroll"]) {
        CGEventRef wheel = CGEventCreateScrollWheelEvent(NULL,kCGScrollEventUnitPixel,2,
            -[args[@"deltaY"] intValue],-[args[@"deltaX"] intValue]);
        if (!wheel) return Failure(@"Cannot create wheel event");
        NSPoint screen = [tab.window convertPointToScreen:location];
        CGEventSetLocation(wheel,CGPointMake(screen.x,NSMaxY(NSScreen.screens.firstObject.frame)-screen.y));
        CGEventSetIntegerValueField(wheel,kCGMouseEventWindowUnderMousePointer,tab.window.windowNumber);
        CGEventSetIntegerValueField(wheel,kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent,tab.window.windowNumber);
        CGEventSetIntegerValueField(wheel,kCGScrollWheelEventIsContinuous,1);
        CGEventSetIntegerValueField(wheel,kCGScrollWheelEventPointDeltaAxis1,-[args[@"deltaY"] intValue]);
        CGEventSetIntegerValueField(wheel,kCGScrollWheelEventPointDeltaAxis2,-[args[@"deltaX"] intValue]);
        CGEventSetTimestamp(wheel,(CGEventTimestamp)(NSProcessInfo.processInfo.systemUptime * NSEC_PER_SEC));
        [tab.web scrollWheel:[NSEvent eventWithCGEvent:wheel]];
        CFRelease(wheel);
    } else {
        BOOL hover = [action isEqual:@"hover"];
        NSInteger count = [action isEqual:@"double_click"] ? 2 : 1;
        for (NSInteger i=1; i<=count; i++) {
            for (int up=0; up<2; up++) {
                NSEventType type = hover ? NSEventTypeMouseMoved : up ? NSEventTypeLeftMouseUp : NSEventTypeLeftMouseDown;
                NSEvent *event = [NSEvent mouseEventWithType:type location:location modifierFlags:0
                    timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:tab.window.windowNumber
                    context:nil eventNumber:0 clickCount:i pressure:up ? 0 : 1];
                if (hover) { [tab.web mouseMoved:event]; break; }
                if (up) [tab.web mouseUp:event];
                else [tab.web mouseDown:event];
            }
        }
    }
    return @{@"value":@YES,@"dispatch":@"responder"};
}

// The event is sent once, before this. Waiting only reads the page, and has its own time.
static void Expect(DMRTab *tab, Object sent, BOOL already, Object expect, NSString *script, Reply done) {
    double seconds = [expect[@"timeoutMs"] ?: @15000 doubleValue]/1000;
    BOOL arrived = [sent[@"outcome"] isEqual:@"dispatched"];
    tab.running = Deadline(seconds, ^(Object seen) {
        tab.committed = nil;
        if ([seen[@"code"] isEqual:@"cancelled"]) return done(Outcome(seen,sent[@"outcome"]));
        if ([seen[@"code"] isEqual:@"process_terminated"]) return done(Outcome(seen,@"ambiguous"));
        if (seen[@"error"]) return done(Outcome(seen,arrived ? @"timeout" : @"ambiguous"));
        // What the page showed all along does not say that an unseen event arrived.
        done(arrived || !already ? Outcome(sent,@"verified") : sent);
    });
    WaitFor(tab,expect,script,NSProcessInfo.processInfo.systemUptime + seconds,YES,tab.running);
}

void Input(DMRTab *tab, Object args, NSString *script, Reply done) {
    double timeoutMs = [args[@"timeoutMs"] ?: @15000 doubleValue];
    double expiry = NSProcessInfo.processInfo.systemUptime + timeoutMs/1000;
    // How far the action has got, for an answer that does not say so itself.
    __block NSString *reached = @"rejected";
    __block BOOL already = NO, over = NO;
    done = Deadline(timeoutMs/1000, ^(Object result) {
        over = YES;
        // The page script may still be looking for its target. Leave that be.
        if ([result[@"code"] isEqual:@"cancelled"]) PageScript(tab,@"globalThis.dormerStop?.()",@{},YES,^(Object told) { (void)told; });
        tab.upload = nil;
        tab.uploadReply = nil;
        if (!result[@"outcome"]) result = Outcome(result,reached);
        if (result[@"error"] || !args[@"expect"]) return done(result);
        Expect(tab,result,already,args[@"expect"],script,done);
    });
    tab.running = done;
    NSMutableDictionary *options = args.mutableCopy;
    if (args[@"sceneId"]) {
        Object observed = WKObservedTarget(tab,args);
        if (observed[@"error"]) return done(observed);
        options[@"observed"] = observed;
    }
    options[@"deadlineMs"] = @(NSDate.date.timeIntervalSince1970 * 1000 + timeoutMs);
    NSString *action = args[@"action"];
    BOOL upload = [action isEqual:@"upload_file"];
    BOOL key = [action isEqual:@"press_key"];
    Object chord = key ? Chord(args) : nil;
    if (chord[@"error"]) return done(chord);
    BOOL native = key || upload || [args[@"native"] boolValue] || (tab.offscreen && !args[@"native"]);
    if ([@[@"right_click",@"select_option",@"type"] containsObject:action]) native = NO;
    if ([action isEqual:@"hover"] && !args[@"native"]) native = NO;
    // A default tab now sits in a hidden window that is ordered out. Native input still
    // needs the visible offscreen window it used to create on first use.
    if (native && (!tab.window || tab.mediaHost || (!tab.offscreen && !tab.window.visible))) {
        if ((!tab.window || tab.mediaHost) && tab.web.superview && tab.web.window != tab.window) return done(Failure(@"Use host input for an embedded view"));
        Present(tab,YES);
    }
    options[@"native"] = @(native);
    // The script can focus or scroll, and without native input it sends the event too. If its answer
    // is lost, to a deadline or a navigation, nothing here can tell.
    reached = native ? @"failed" : @"ambiguous";
    PageScript(tab,[WKSceneState stringByAppendingString:script],options,YES,^(Object result) {
        if (over) return;
        Object value = result[@"value"];
        // The script says how far it got when it is done with the action, whether it refused or sent it.
        if ([value isKindOfClass:NSDictionary.class] && value[@"outcome"]) return done(value);
        if (result[@"error"]) return done(result);
        if (![value isKindOfClass:NSDictionary.class]) return done(Failure(@"No answer from the page"));
        already = [value[@"already"] boolValue];
        if (NSProcessInfo.processInfo.systemUptime >= expiry) return done(Problem(@"timeout",@"Input timed out"));
        __block Object status = nil;
        Object issue = upload ? [tab prepareUpload:args[@"path"]] : nil;
        if (issue) return done(Outcome(issue,@"rejected"));
        // Handed to WebKit, which answers nothing. An arrival is what the page script saw.
        Reply arrived = ^(Object status) {
            NSMutableDictionary *told = [status mutableCopy];
            told[@"target"] = value[@"target"];
            done(told);
        };
        if (upload) {
            double remaining = expiry - NSProcessInfo.processInfo.systemUptime;
            if (remaining <= 0) return done(Problem(@"timeout",@"Upload timed out"));
            // WebKit asking for the file is the arrival of this click.
            tab.uploadReply = Deadline(MIN(remaining,2), ^(Object status) {
                tab.uploadReply = nil;
                tab.upload = nil;
                if (status[@"error"]) done(status);
                else arrived(Outcome(status,@"dispatched"));
            });
        } else {
            // Ask first: WebKit can queue the event behind a round trip to the renderer, and a
            // navigation it causes replaces the isolated world that would answer.
            PageScript(tab,@"return await globalThis.dormerMouseUp",@{},YES,^(Object seen) {
                arrived(Outcome(status,[seen[@"value"] isEqual:@YES] ? @"dispatched" : @"ambiguous"));
            });
        }
        status = key ? Key(tab,chord) : Pointer(tab,args,value);
        if (!status[@"error"]) reached = @"ambiguous";
        else if (upload) tab.uploadReply(status);
        else done(status);
    });
}
