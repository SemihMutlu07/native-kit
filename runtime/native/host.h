#pragma once
#import <AppKit/AppKit.h>
#import <ImageIO/ImageIO.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>

typedef NSDictionary<NSString *, id> *Object;
typedef void (^Reply)(Object);
static inline Object Problem(NSString *code, NSString *reason) {
    return @{@"error": reason ?: @"Native operation failed", @"code":code};
}
static inline Object Failure(NSString *reason) {
    return Problem(@"operation_failed", reason);
}
// How far a preview_act got. See web/page.blood for what the page script says itself.
static inline Object Outcome(Object result, NSString *outcome) {
    NSMutableDictionary *told = [result mutableCopy];
    told[@"outcome"] = outcome;
    return told;
}
static inline NSString *Text(const void *bytes, size_t size) {
    return [[NSString alloc] initWithBytes:bytes length:size encoding:NSUTF8StringEncoding];
}
void WebCall(NSString *name, Object args, NSString *script, Reply done);
void SceneSubmit(Object (^operation)(void), Reply done);
void SceneShutdown(void);
void DisposeTabs(void);
// The tabs of an embedding app, Scene ones too. A session leaves those to the end of its process.
void CloseTabs(void);
void SceneCall(NSString *name, Object args, NSString *script, Reply done);
// The session command being carried out, or nil. What it starts later goes on as that command with Resume.
id Current(void);
// Whether that command has been called off, even if what it did last could not be.
BOOL Cancelled(void);
// Calls a command off as a cancel line does.
void CallOff(id job);
// A direct call has no session command. This one lets it be called off as well.
id NewJob(void);
void Resume(id job, dispatch_block_t work);
// How to end the thing a command now waits for. It is called at once if the command has been cancelled.
void OnCancel(id job, Reply finish);
// Do the work on another thread and answer here. A cancel answers instead until that thread begins.
void HandOver(Object (^operation)(void), Reply done, void (^submit)(dispatch_block_t work));
void Invoke(NSString *domain, NSString *name, Object args, NSString *script, Reply done);
BOOL Streaming(void);
// What a preview_run answers when it does not get to its end.
Object StoppedRun(NSUInteger at, NSArray *ran, Object why);
void DMREnqueue(NSString *domain, NSString *name, Object args, NSString *script);
void Pump(void);
uint64_t Store(NSData *data);
NSData *Encoded(Object result);
// A Scene answer comes as the engine's bytes. This is what it says, and any other answer as it is.
Object Decoded(Object result);
NSView *DMRView(NSString *tab);
Object PrepareSceneFrames(Object args);
Object MediaCall(NSString *name, Object args);
NSData *DMRSnapshotPNG(CGImageRef image, BOOL video);
Object Snapshot(CGImageRef image, NSString *path, NSString *caption);
Object VideoImage(CGImageRef image, NSString *path, NSString *caption);
