#import "tab.h"

// One preview_run is one job in its tab's lane. Its steps go through Invoke like any other call, one
// after the other, and none is made twice.

static const NSUInteger replyLimit = 1048576;

// `at` counts from 1. A step the run never started is not among those that ran.
Object StoppedRun(NSUInteger at, NSArray *ran, Object why) {
    NSString *code = why[@"code"] ?: @"operation_failed";
    return @{@"error":[NSString stringWithFormat:@"Stopped at step %lu: %@",(unsigned long)at,why[@"error"]], @"code":code,
        @"outcome":[code isEqual:@"cancelled"] ? @"cancelled" : @"stopped", @"stoppedAt":@(at), @"steps":ran};
}

static NSNumber *Clipped(NSNumber *asked, double left) {
    return @(MAX(1,(NSInteger)MIN([asked ?: @15000 doubleValue],left*1000)));
}

// Why a run that was called off ends: by its own deadline or by a cancel.
static Object Ending(Object run) {
    return run[@"late"] ? Problem(@"timeout",@"The run is out of time") : Problem(@"cancelled",@"Cancelled");
}

// `size` is what the steps that ran take of the reply.
static void RunNext(NSMutableDictionary *run, double deadline, NSMutableArray *ran, NSUInteger size, Reply done) {
    NSArray *steps = run[@"steps"];
    NSUInteger at = ran.count;
    if (at == steps.count) {
        BOOL acted = NO, expected = YES;
        for (Object step in steps) if (step[@"act"]) {
            acted = YES;
            if (!step[@"act"][@"expect"]) expected = NO;
        }
        return done(@{@"value":@YES, @"outcome":@"completed", @"verified":@((BOOL)(acted && expected)), @"steps":ran});
    }
    double begun = NSProcessInfo.processInfo.systemUptime, left = deadline-begun;
    if (left <= 0 && !Cancelled()) run[@"late"] = @YES;
    if (left <= 0 || Cancelled()) return done(StoppedRun(at+1,ran,Ending(run)));

    NSString *kind = [steps[at] allKeys].firstObject;
    NSArray *tool = @{@"act":@[@"web",@"preview_act"], @"wait":@[@"web",@"preview_wait_for"],
        @"observe":@[@"scene",@"scene_query"], @"clock":@[@"scene",@"clock_step"]}[kind];
    NSMutableDictionary *args = [steps[at][kind] mutableCopy];
    args[@"tabId"] = run[@"tabId"] ?: @"default";
    BOOL act = [kind isEqual:@"act"], observe = [kind isEqual:@"observe"];
    if (act || [kind isEqual:@"wait"]) args[@"timeoutMs"] = Clipped(args[@"timeoutMs"],left);
    // The deadline ends the wait for a result and says that the event was sent. A direct call to Scene waits
    // on this thread, where no timer can end it.
    if (args[@"expect"] && !Streaming() && !DMRTabForKey(args[@"tabId"])) {
        NSMutableDictionary *expect = [args[@"expect"] mutableCopy];
        expect[@"timeoutMs"] = Clipped(expect[@"timeoutMs"],left);
        args[@"expect"] = expect;
    }
    NSString *needed = !act ? nil : args[@"expect"] ? @"verified" : @"dispatched";
    __block BOOL over = NO;
    Reply ended = ^(Object answer) {
        if (over) return;
        over = YES;
        run[@"step"] = nil;
        answer = Decoded(answer);
        // The deadline ends a step as a cancel does, which says how far it got. Only the reason differs.
        if ([answer[@"code"] isEqual:@"cancelled"]) {
            NSMutableDictionary *told = [answer mutableCopy];
            [told addEntriesFromDictionary:Ending(run)];
            answer = told;
        }
        NSNumber *ms = @(lround((NSProcessInfo.processInfo.systemUptime-begun)*1000));
        NSMutableDictionary *entry = [@{@"kind":kind, @"ms":ms} mutableCopy];
        for (NSString *field in @[@"outcome",@"target",@"error",@"code"]) entry[field] = answer[field];
        if (observe && !answer[@"error"]) entry[@"result"] = answer;
        Object issue = answer[@"error"] ? answer : nil;
        if (!issue && needed && ![answer[@"outcome"] isEqual:needed])
            issue = Problem(@"unexpected_outcome",[NSString stringWithFormat:@"The action ended as %@, not %@",answer[@"outcome"],needed]);
        // Leave room for how the run ends. An error is said twice, in its step and for the run.
        NSUInteger cost = Encoded(entry).length+1;
        if (size + cost*(issue ? 2 : 1) + 1024 > replyLimit) {
            issue = Problem(@"result_too_large",@"The step ran, but its answer would take the reply past 1 MiB");
            entry = [issue mutableCopy];
            entry[@"kind"] = kind;
            entry[@"ms"] = ms;
            entry[@"outcome"] = answer[@"outcome"];
        }
        [ran addObject:entry];
        if (!issue) return RunNext(run,deadline,ran,size+cost,done);
        done(StoppedRun(ran.count,ran,Cancelled() ? Ending(run) : issue));
    };
    run[@"step"] = ended;
    run[@"acting"] = act ? @YES : nil;
    Invoke(tool[0],tool[1],args,run[@"scripts"][tool[1]] ?: @"",ended);
}

void Run(Object args, NSString *script, Reply done) {
    NSMutableDictionary *run = [args mutableCopy];
    // One script is passed for each tool, so this one holds those of the steps, by tool name.
    run[@"scripts"] = [NSJSONSerialization JSONObjectWithData:[script dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil];
    double seconds = [args[@"timeoutMs"] ?: @30000 doubleValue]/1000;
    id job = Current() ?: NewJob();
    __block NSMutableDictionary *live = run;
    // dispatch_after may be late by a tenth of the time it was given.
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER,0,DISPATCH_TIMER_STRICT,dispatch_get_main_queue());
    dispatch_source_set_timer(timer,dispatch_time(DISPATCH_TIME_NOW,seconds*NSEC_PER_SEC),DISPATCH_TIME_FOREVER,NSEC_PER_MSEC);
    dispatch_source_set_event_handler(timer, ^{ Resume(job, ^{
        if (!live) return;
        if (!Cancelled()) live[@"late"] = @YES;
        CallOff(job);
        // Scene finishes what it has begun. Leave it to that, as nobody can say how it will end.
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,100*NSEC_PER_MSEC),dispatch_get_main_queue(), ^{ Resume(job, ^{
            Reply step = live[@"step"];
            if (step) step(live[@"acting"] ? Outcome(Ending(live),@"ambiguous") : Ending(live));
        }); });
    }); });
    dispatch_resume(timer);
    Resume(job, ^{
        RunNext(run,NSProcessInfo.processInfo.systemUptime+seconds,[NSMutableArray array],0,^(Object result) {
            live = nil;
            dispatch_source_cancel(timer);
            done(result);
        });
    });
}
