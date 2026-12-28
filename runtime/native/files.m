#import "tab.h"
#include <fcntl.h>
#include <sys/stat.h>

// Referenced from the lifecycle unit so static consumers pull in the delegate category.
void DMRCancelTransfers(DMRTab *tab) { [tab cancelTransfers]; }

// Text from a page or a server, short enough for an event. Half a surrogate pair would not survive as JSON.
NSString *Clip(NSString *text) {
    if (text.length > 200) text = [text substringToIndex:200];
    NSData *bytes = [text dataUsingEncoding:NSUTF8StringEncoding allowLossyConversion:YES];
    return bytes ? [[NSString alloc] initWithData:bytes encoding:NSUTF8StringEncoding] : @"";
}

@implementation DMRTab (Files)
// Nobody is there to answer, so a page never waits. The caller reads what was asked and answered.
- (void)asked:(NSString *)kind message:(NSString *)message answer:(id)answer {
    [self event:@"dialog" data:@{@"kind":kind,@"message":Clip(message),@"answer":answer}];
}
- (void)webView:(WKWebView *)view runJavaScriptAlertPanelWithMessage:(NSString *)message
        initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(void))complete {
    [self asked:@"alert" message:message answer:@YES];
    complete();
}
- (void)webView:(WKWebView *)view runJavaScriptConfirmPanelWithMessage:(NSString *)message
        initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(BOOL))complete {
    [self asked:@"confirm" message:message answer:@NO];
    complete(NO);
}
- (void)webView:(WKWebView *)view runJavaScriptTextInputPanelWithPrompt:(NSString *)prompt defaultText:(NSString *)text
        initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSString *))complete {
    [self asked:@"prompt" message:prompt answer:NSNull.null];
    complete(nil);
}
- (void)webView:(WKWebView *)view requestMediaCapturePermissionForOrigin:(WKSecurityOrigin *)origin
        initiatedByFrame:(WKFrameInfo *)frame type:(WKMediaCaptureType)type decisionHandler:(void (^)(WKPermissionDecision))decide {
    NSString *kind = type == WKMediaCaptureTypeCamera ? @"camera" : type == WKMediaCaptureTypeMicrophone ? @"microphone" : @"camera_and_microphone";
    [self event:@"permission.denied" data:@{@"kind":kind}];
    decide(WKPermissionDecisionDeny);
}
// WebKit asks nobody in the public delegate before a page captures the screen. It shows the system's
// picker over whatever the person at this Mac is doing, and one click there hands a page their screen.
// It does ask this, which is not in the public headers, so a WebKit without it would show the picker again.
- (void)_webView:(WKWebView *)view requestDisplayCapturePermissionForOrigin:(WKSecurityOrigin *)origin
        initiatedByFrame:(WKFrameInfo *)frame withSystemAudio:(BOOL)audio decisionHandler:(void (^)(NSInteger))decide {
    [self event:@"permission.denied" data:@{@"kind":@"screen"}];
    decide(0);
}
- (void)webView:(WKWebView *)view requestGeolocationPermissionForOrigin:(WKSecurityOrigin *)origin
        initiatedByFrame:(WKFrameInfo *)frame decisionHandler:(void (^)(WKPermissionDecision))decide {
    [self event:@"permission.denied" data:@{@"kind":@"geolocation"}];
    decide(WKPermissionDecisionDeny);
}
- (void)acceptDownload:(WKDownload *)download {
    download.delegate = self;
}
- (void)download:(WKDownload *)download decideDestinationUsingResponse:(NSURLResponse *)response
        suggestedFilename:(NSString *)filename completionHandler:(void (^)(NSURL *))complete {
    if (!self.downloadDirectory || !Permitted(response.URL,self.origin,self.local)) return complete(nil);
    // Never interpret a server-supplied filename as a destination path.
    NSString *name = [NSUUID.UUID.UUIDString stringByAppendingPathExtension:@"download"];
    NSURL *dest = [NSURL fileURLWithPath:[self.downloadDirectory stringByAppendingPathComponent:name]];
    self.downloads[dest.path] = download;
    [self event:@"download.started" data:@{@"path":dest.path,@"suggestedName":filename ?: @""}];
    complete(dest);
}
- (void)downloadDidFinish:(WKDownload *)download {
    NSString *path = [self.downloads allKeysForObject:download].firstObject;
    if (!path) return;
    [self.downloads removeObjectForKey:path];
    [self event:@"download.finished" data:@{@"path":path}];
}
- (void)download:(WKDownload *)download didFailWithError:(NSError *)error resumeData:(NSData *)data {
    NSString *path = [self.downloads allKeysForObject:download].firstObject;
    if (path) {
        [self.downloads removeObjectForKey:path];
        [NSFileManager.defaultManager removeItemAtPath:path error:nil];
    }
    [self event:@"download.failed" data:Failure(error.localizedDescription)];
}
// Downloads are stopped by dispose, which waits for them.
- (void)cancelTransfers {
    for (NSURL *url in self.uploads) [NSFileManager.defaultManager removeItemAtURL:url error:nil];
}
- (Object)prepareUpload:(NSString *)name {
    if (!self.uploadRoot || !name.length || ![name.lastPathComponent isEqual:name] || [name containsString:@"/"] || self.uploads.count >= 32)
        return Problem(@"policy",@"Choose a single file within uploadRoot");
    int root = open(self.uploadRoot.fileSystemRepresentation,O_DIRECTORY | O_NOFOLLOW | O_RDONLY);
    if (root < 0) return Failure(@"Cannot open upload root");
    int fd = openat(root,name.fileSystemRepresentation,O_NOFOLLOW | O_RDONLY | O_NONBLOCK);
    close(root);
    if (fd < 0) return Failure(@"Cannot open upload file");
    NSFileHandle *file = [[NSFileHandle alloc] initWithFileDescriptor:fd closeOnDealloc:YES];
    struct stat st;
    if (fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_size > 16777216) return Failure(@"Expected a regular file up to 16 MiB");
    NSData *bytes = [file readDataUpToLength:16777217 error:nil];
    if (!bytes || bytes.length != (NSUInteger)st.st_size) return Failure(@"Cannot read upload file");
    NSURL *dir = [NSURL fileURLWithPath:[NSTemporaryDirectory() stringByAppendingPathComponent:NSUUID.UUID.UUIDString]];
    if (![NSFileManager.defaultManager createDirectoryAtURL:dir withIntermediateDirectories:NO attributes:@{NSFilePosixPermissions:@0700} error:nil])
        return Failure(@"Cannot stage file");
    [self.uploads addObject:dir];
    NSURL *target = [dir URLByAppendingPathComponent:name];
    if (![bytes writeToURL:target options:NSDataWritingWithoutOverwriting error:nil]) return Failure(@"Cannot stage file");
    self.upload = target;
    return nil;
}
- (void)webView:(WKWebView *)view runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
        initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSArray<NSURL *> *))complete {
    NSURL *file = self.upload;
    Reply reply = self.uploadReply;
    if (!reply || !file || !frame.isMainFrame || parameters.allowsDirectories ||
        !Permitted(frame.request.URL,self.origin,self.local)) return complete(nil);
    self.upload = nil;
    complete(@[file]);
    reply(@{@"value":@YES,@"dispatch":@"responder"});
}
@end
