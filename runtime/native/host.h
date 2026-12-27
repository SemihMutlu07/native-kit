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
void SceneCall(NSString *name, Object args, NSString *script, Reply done);
void Invoke(NSString *domain, NSString *name, Object args, NSString *script, Reply done);
BOOL Streaming(void);
void DMREnqueue(NSString *domain, NSString *name, Object args, NSString *script);
void Pump(void);
uint64_t Store(NSData *data);
NSData *Encoded(Object result);
NSView *DMRView(NSString *tab);
Object PrepareSceneFrames(Object args);
Object MediaCall(NSString *name, Object args);
NSData *DMRSnapshotPNG(CGImageRef image, BOOL video);
Object Snapshot(CGImageRef image, NSString *path, NSString *caption);
Object VideoImage(CGImageRef image, NSString *path, NSString *caption);
