#import "tab.h"

extern CFDataRef DMRScenePNG(const uint8_t *, size_t, size_t);
extern void dormer_scene_set_png_encoder(CFDataRef (*encode)(const uint8_t *, size_t, size_t));
extern uint32_t dormer_scene_abi_version(void);
extern uint64_t dormer_scene_call(const uint8_t *name, size_t name_len,
                                  const uint8_t *args, size_t args_len,
                                  uint8_t *out, size_t cap);
extern uint64_t dormer_scene_read(uint8_t *out, size_t cap);

extern void dormer_scene_last_error(uint8_t *out, size_t cap, size_t *out_len);

// A serial GCD queue can migrate between threads. Keep the QuickJS heap,
// native response slots and unclaimed IOSurfaces on one thread per session.
@interface DMRSceneThread : NSThread
- (void)execute:(dispatch_block_t)operation;
@end

@implementation DMRSceneThread
- (void)main {
    @autoreleasepool {
        NSRunLoop *loop = NSRunLoop.currentRunLoop;
        [loop addPort:NSPort.port forMode:NSDefaultRunLoopMode];
        while (!self.cancelled) @autoreleasepool {
            [loop runMode:NSDefaultRunLoopMode beforeDate:NSDate.distantFuture];
        }
    }
}
- (void)execute:(dispatch_block_t)operation { operation(); }
@end

static DMRSceneThread *worker;

void SceneSubmit(Object (^operation)(void), Reply done) {
    HandOver(operation, done, ^(dispatch_block_t work) {
        if (!worker) {
            worker = [DMRSceneThread new];
            worker.name = @"dormer.scene";
            worker.stackSize = 4 * 1024 * 1024;
            worker.qualityOfService = NSQualityOfServiceUserInitiated;
            [worker start];
        }
        [worker performSelector:@selector(execute:) onThread:worker withObject:work waitUntilDone:NO];
    });
}

void SceneShutdown(void) {
    if (!worker) return;
    [worker performSelector:@selector(cancel) onThread:worker withObject:nil waitUntilDone:YES];
    worker = nil;
}

Object SceneRustCall(NSString *name, Object args) {
    if (dormer_scene_abi_version() != 1) return Failure(@"Incompatible Scene ABI");
    static dispatch_once_t once;
    dispatch_once(&once, ^{ dormer_scene_set_png_encoder(DMRScenePNG); });
    // Match WebKit: save without output writes a fresh temporary PNG.
    if ([name isEqual:@"preview_snapshot"] && [args[@"save"] boolValue] && !args[@"output"]) {
        NSMutableDictionary *saved = [args mutableCopy];
        saved[@"output"] = [NSTemporaryDirectory() stringByAppendingPathComponent:
            [NSUUID.UUID.UUIDString stringByAppendingPathExtension:@"png"]];
        args = saved;
    }
    NSData *nameData = [name dataUsingEncoding:NSUTF8StringEncoding];
    NSData *argData = [NSJSONSerialization dataWithJSONObject:args ?: @{} options:0 error:NULL];
    if (!nameData || !argData) return Failure(@"Failed to encode scene arguments");
    NSMutableData *buf = [NSMutableData dataWithLength:65536];
    uint64_t needed = dormer_scene_call(nameData.bytes, nameData.length, argData.bytes, argData.length,
                                        buf.mutableBytes, buf.length);
    // From here on the engine may have acted, whatever becomes of its answer.
    Object (^lost)(Object) = ^Object(Object problem) {
        return [name isEqual:@"preview_act"] ? Outcome(problem, @"ambiguous") : problem;
    };
    if (!needed) {
        size_t length = 0;
        dormer_scene_last_error(buf.mutableBytes, buf.length, &length);
        NSString *reason = length ? Text(buf.bytes, MIN(length,buf.length)) : @"Scene FFI call failed";
        if ([reason hasPrefix:@"Scene worker lost:"]) return lost(Problem(@"worker_lost", reason));
        return lost(Failure(reason));
    }
    if (needed > buf.length) {
        buf.length = (NSUInteger)needed;
        if (dormer_scene_read(buf.mutableBytes, buf.length) != needed)
            return lost(Failure(@"Scene FFI read failed"));
    } else {
        buf.length = (NSUInteger)needed;
    }
    // Only routing and tab ownership require native inspection. Pass all other
    // Rust JSON through once, including node arrays and base64 screenshots.
    if (![name isEqual:@"scene_fixture_script"] && ![name isEqual:@"preview_wait_for"] && ![name isEqual:@"scene_can_open"] && ![name isEqual:@"preview_open"] &&
        ![name isEqual:@"tab_fork"] && ![name isEqual:@"preview_close"])
        return @{@"dormerEncodedReply":buf};
    id decoded = [NSJSONSerialization JSONObjectWithData:buf options:0 error:NULL];
    return [decoded isKindOfClass:NSDictionary.class] ? decoded : Failure(@"Invalid JSON from scene kernel");
}

static NSMutableDictionary<NSString *, Object> *wkScenes;
static NSMutableArray<NSString *> *wkSceneOrder;
static NSUInteger wkFrameSeq;

void ForgetWKScenes(NSString *key) {
    for (NSString *sceneId in wkSceneOrder.copy) {
        if (![wkScenes[sceneId][@"tabId"] isEqual:key]) continue;
        [wkScenes removeObjectForKey:sceneId];
        [wkSceneOrder removeObject:sceneId];
    }
}

static void RememberScene(Object frame) {
    NSString *sceneId = frame[@"sceneId"];
    if (!sceneId) return;
    if (!wkScenes) {
        wkScenes = [NSMutableDictionary dictionary];
        wkSceneOrder = [NSMutableArray array];
    }
    wkScenes[sceneId] = frame;
    [wkSceneOrder addObject:sceneId];
    while (wkSceneOrder.count > 64) {
        [wkScenes removeObjectForKey:wkSceneOrder.firstObject];
        [wkSceneOrder removeObjectAtIndex:0];
    }
}

// The widest part of the page that holds the node and no more nodes that read like it than its
// parent does. In a list that is the row, which tells the button of one row from the next.
// A node that reads like no other has none. Scene's surroundings() is the same rule. A frame is
// named by its title, so the root of its document stands for what it shows.
static Object Surroundings(NSArray *nodes, Object target) {
    Object (^parent)(Object) = ^Object(Object node) {
        NSInteger at = [node[@"parent"] integerValue];
        return at >= 0 && at < [node[@"id"] integerValue] && at < (NSInteger)nodes.count ? nodes[at] : nil;
    };
    NSMutableDictionary *alike = [NSMutableDictionary dictionary];
    for (Object node in nodes) {
        if (![node[@"tag"] isEqual:target[@"tag"]] || ![node[@"role"] isEqual:target[@"role"]] ||
            ![node[@"name"] isEqual:target[@"name"]]) continue;
        for (Object at = parent(node); at; at = parent(at)) alike[at[@"id"]] = @([alike[at[@"id"]] integerValue] + 1);
    }
    Object near = parent(target), holder = nil;
    for (Object at = near; at; at = parent(at)) {
        if (![alike[at[@"id"]] isEqual:alike[near[@"id"]]]) return holder;
        if (![@[@"iframe", @"frame"] containsObject:at[@"tag"]]) holder = at;
    }
    return nil;
}

// What the observation in sceneId recorded about the target, or why it cannot be used.
// The page script compares it with the element in the turn that acts.
Object WKObservedTarget(DMRTab *tab, Object args) {
    if (![args[@"locator"] hasPrefix:@"scene-node="])
        return Problem(@"invalid_arguments", @"On WebKit sceneId requires a scene-node= locator");
    Object frame = wkScenes[args[@"sceneId"]];
    if (![frame[@"tabId"] isEqual:tab.key])
        return Problem(@"stale_target", @"Observation has expired or belongs to another document");
    // A walk that left nodes out cannot say what else read like the target.
    if (!frame[@"complete"])
        return Problem(@"invalid_arguments", @"On WebKit sceneId requires an observation of the whole page, taken without filters and not cut short");
    NSString *key = [args[@"locator"] substringFromIndex:11];
    for (Object node in frame[@"nodes"])
        if ([node[@"nodeKey"] isEqual:key]) {
            Object holder = Surroundings(frame[@"nodes"], node);
            return @{@"documentId":frame[@"documentId"], @"node":node,
                @"holder":holder ? @{@"nodeKey":holder[@"nodeKey"], @"name":holder[@"name"]} : NSNull.null};
        }
    return Problem(@"stale_target", @"Target was not in that observation");
}

// Runs in the private content world with the functions web/page.blood gives scene_query and
// preview_act. What it keeps there is under a symbol: a page can name an element or a frame after any string property of
// the window, in every world.
NSString *const WKSceneState = @
    "globalThis[Symbol.for('dormer.scene')] ||= (() => {"
    "  const roles = {__proto__:null,a:'link',button:'button',textarea:'textbox',select:'combobox',"
    "    img:'img',nav:'navigation',main:'main',article:'article',li:'listitem',ul:'list',ol:'list',"
    "    h1:'heading',h2:'heading',h3:'heading',h4:'heading',h5:'heading',h6:'heading'};"
    "  const inputRoles = {checkbox:'checkbox',radio:'radio',button:'button',submit:'button',range:'slider'};"
    // Both directions are weak, so a key never keeps an element alive.
    "  const keys = new WeakMap(), elements = new Map(), prefix = crypto.getRandomValues(new Uint32Array(4)).join('-');"
    "  let next = 0;"
    "  const keyOf = el => {"
    "    if (!keys.has(el)) keys.set(el, 'wk:' + prefix + ':' + next++);"
    "    const key = keys.get(el);"
    "    if (!elements.has(key)) elements.set(key, new WeakRef(el));"
    "    return key;"
    "  };"
    // An open shadow root or the document of a frame. A closed root and another origin's frame answer null.
    "  const inner = el => safe(el).shadowRoot || (/^i?frame$/.test(safe(el).localName) ? el.contentDocument : null);"
    // Every element below a root in document order, and undefined where it nests too deep to follow.
    "  function* below(root, depth = 0) {"
    "    const walker = safe(safe(root).ownerDocument || root).createTreeWalker(root, 1);"
    "    for (let el = safe(root).nodeType === 1 ? root : walker.nextNode(); el; el = walker.nextNode()) {"
    "      yield el;"
    "      const more = inner(el);"
    "      if (more && depth < 16) yield* below(more, depth + 1);"
    "      else if (more) yield;"
    "    }"
    "  }"
    // The part of that the budget allows, and which of it innerText cannot read whole: it does not
    // enter slots, shadow roots or frames.
    "  const walk = root => {"
    "    const list = [], mixed = new WeakSet();"
    "    let cut = false;"
    "    for (const el of below(root)) {"
    "      cut ||= !el || list.length === 20000;"
    "      if (!el) continue;"
    "      if (list.length === 20000) break;"
    "      list.push(el);"
    "      if (safe(el).localName === 'slot' || inner(el)) for (let at = el; at && !mixed.has(at); at = outside(at)) mixed.add(at);"
    "    }"
    "    return {list, mixed, cut, steps:100000};"
    "  };"
    // The text of such an element as it is laid out. Bounded for each and for the whole walk, as a page
    // can nest what it likes.
    "  const gather = (start, whole) => {"
    "    const stack = [start];"
    "    let text = '';"
    "    for (let steps = 500; stack.length && steps-- && whole.steps && text.length < 4096; whole.steps--) {"
    "      const el = stack.pop();"
    "      if (typeof el === 'string') { text += el; continue; }"
    "      const node = safe(el), tag = node.localName, {display, visibility} = getComputedStyle(el), bare = display === 'contents';"
    // What is in a field is no part of a name, nor is what has no box, such as a closed menu.
    "      if (tag === 'select' || tag === 'textarea' || (!bare && !node.getClientRects().length)) continue;"
    "      const gap = tag !== 'br' && (bare || /^inline/.test(display)) ? '' : ' ';"
    "      if (!whole.mixed.has(el) && !bare) { text += gap + (node.innerText ?? '') + gap; continue; }"
    "      const frame = /^i?frame$/.test(tag), given = tag === 'slot' ? node.assignedNodes() : [];"
    // A frame shows its document to what is around it. Its own name is its title.
    "      const parts = given.length ? given : !frame ? (node.shadowRoot || node).childNodes :"
    "        el === start || !el.contentDocument ? [] : [safe(el.contentDocument).documentElement];"
    "      const shown = Array.prototype.slice.call(parts, 0, 500).flatMap(part => {"
    "        const type = part && safe(part).nodeType;"
    "        if (type !== 3 || visibility !== 'visible') return type === 1 ? [part] : [];"
    "        const range = safe(part.ownerDocument).createRange();"
    "        range.selectNode(part);"
    "        return range.getClientRects().length ? [part.data.slice(0,4096)] : [];"
    "      });"
    "      stack.push(gap, ...shown.reverse(), gap);"
    "    }"
    "    return text;"
    "  };"
    // 256 characters, as in Scene. Half a surrogate pair would not survive as JSON.
    "  const clip = text => Array.from((text || '').slice(0,512)).slice(0,256).join('').toWellFormed();"
    "  const visible = el => {"
    "    const r = safe(el).getBoundingClientRect(), cs = getComputedStyle(el);"
    "    return (r.width || r.height) && cs.visibility === 'visible' && cs.display !== 'none' && Number(cs.opacity) !== 0;"
    "  };"
    // What a row says about an element, or null when it is not on show. What is in a frame or a
    // shadow root is only on show when that is.
    "  const look = el => {"
    "    let shown = visible(el);"
    "    for (let at = el; shown && at;) {"
    "      if (safe(at).closest('[aria-hidden=true], [inert]')) return null;"
    "      const root = safe(safe(at).getRootNode());"
    "      if (root.nodeType === 11) { at = root.host; continue; }"
    "      at = safe(safe(at).ownerDocument).defaultView?.frameElement;"
    "      shown = !at || visible(at);"
    "    }"
    "    if (!shown) return null;"
    // A disabled control cannot be used or focused, as in Scene.
    "    const node = safe(el), {tag, role} = kindOf(el), disabled = node.matches(':disabled'), focusable = !disabled && node.tabIndex >= 0;"
    "    const interactive = !disabled && (focusable || node.isContentEditable || node.hasAttribute('onclick') ||"
    "      ['button','link','textbox','radio','checkbox','combobox','slider'].includes(role));"
    "    const {x, y, width:w, height:h} = boxOf(el);"
    "    return {tag, role, box:{x,y,w,h}, interactive, disabled, focusable};"
    "  };"
    "  const kindOf = el => {"
    "    const node = safe(el), tag = clip(node.localName);"
    "    return {tag, role:clip(node.getAttribute('role')) || (tag==='input' ? inputRoles[node.type]||'textbox' : roles[tag]) || 'generic'};"
    "  };"
    // A hidden label still names its target, but its text would include the value of a text area.
    "  const words = el => {"
    "    const node = safe(el), hidden = !node.getClientRects().length;"
    "    return hidden && (node.localName==='textarea' || node.querySelector('textarea')) ? '' : (node.innerText ?? node.textContent).trim();"
    "  };"
    // The name, and whether the page wrote it for this element rather than in its contents.
    "  const nameOf = (el, whole = walk(el)) => {"
    "    const node = safe(el), ids = (node.getAttribute('aria-labelledby') || '').match(/\\S+/g) || [], root = safe(node.getRootNode());"
    "    const written = ids.slice(0,32).map(id => root.getElementById(id)).filter(Boolean).map(words).join(' ').trim() ||"
    "      (node.getAttribute('aria-label') || '').trim() || Array.from(node.labels || [], words).join(' ').trim() || (node.alt || '').trim();"
    // One space for any run of white space, as in Scene. Bound the text before the search.
    // A field is named by its hint, never by what it holds. A button input says its value.
    "    const tag = node.localName, button = tag==='input' && /^(button|submit|reset)$/.test(node.type);"
    "    const shows = () => whole.mixed.has(el) ? gather(el, whole).trim() : node.innerText;"
    "    const text = written || (button ? node.value : tag==='select' ? '' : shows()) || node.placeholder || node.title || '';"
    "    return {name:clip(text.slice(0,4096).replace(/\\s+/g,' ').trim()), labelled:!!written};"
    "  };"
    "  const called = (el, {role, name}, whole) => kindOf(el).role === role && nameOf(el, whole).name === name;"
    // The one element whose row has this role and name. A walk that was cut short, or not done in
    // time, cannot say that it is the only one.
    "  const find = (named, end) => {"
    "    const whole = walk(document);"
    "    let found;"
    "    for (const el of whole.list) {"
    "      if (performance.now() >= end) { whole.cut = true; break; }"
    "      if (!called(el, named, whole) || !look(el)) continue;"
    "      if (found) refuse('ambiguous_target', 'Several elements have that role and name');"
    "      found = el;"
    "    }"
    "    if (whole.cut || !whole.steps) refuse('operation_failed', 'The page is too large to find one element by role and name');"
    "    return found;"
    "  };"
    // The target of an action, as its row reads. Only what has a row has a key.
    "  const tell = el => ({...kindOf(el), name:nameOf(el).name, ...(look(el) && {nodeKey:keyOf(el)})});"
    // What the control says about itself, never what is typed in it. The keys and the order of
    // sources are Scene's. The properties are live, so a choice made by script or by hand counts.
    "  const stateOf = el => {"
    "    const node = safe(el), tag = node.localName, type = tag==='input' ? node.type : '';"
    "    const aria = (name, mixed) => {"
    "      const value = (node.getAttribute('aria-'+name) || '').toLowerCase();"
    "      return value==='true' || (value==='false' ? false : mixed && value==='mixed' ? value : undefined);"
    "    };"
    "    const toggle = type==='checkbox' || type==='radio';"
    "    const field = tag==='textarea' || (tag==='select' && !node.multiple) || (tag==='input' && !toggle &&"
    "      !['button','submit','reset','image','hidden','file','range','color'].includes(type));"
    "    const all = {expanded:aria('expanded'), pressed:aria('pressed',true), selected:aria('selected'),"
    "      checked:aria('checked',true) ?? (toggle ? (type==='checkbox' && node.indeterminate ? 'mixed' : node.checked) : undefined),"
    "      filled:field ? !!node.value : undefined};"
    "    return Object.fromEntries(Object.entries(all).filter(([,value]) => value !== undefined));"
    "  };"
    // Holds what is still on the page plus the last walk, however much the page replaces.
    "  const sweep = () => {"
    "    for (const [key, ref] of elements) {"
    "      const el = ref.deref();"
    "      if (!el || !onPage(el)) elements.delete(key);"
    "    }"
    "  };"
    // Whether an element still reads as an observation recorded it. The box may move.
    "  const same = (el, seen, before, ignoreState) => {"
    "    const now = {...seen, ...nameOf(el)}, state = stateOf(el);"
    "    return ['tag','role','name','interactive','disabled'].every(field => now[field]===before[field]) &&"
    "      (ignoreState || ['expanded','pressed','checked','selected','filled'].every(key => state[key]===before.state?.[key]));"
    "  };"
    "  return {documentId:prefix, elements, sweep, walk, keyOf, look, nameOf, called, find, tell, stateOf, same};"
    "})();";

static NSString *const WKSceneScript = @
    "const {role, selector, text, rect, interactiveOnly, within, maxNodes = 500} = options;"
    "const scene = globalThis[Symbol.for('dormer.scene')];"
    "scene.sweep();"
    "const nodes = [], labelled = [];"
    "const ids = new WeakMap();"
    "let top = document;"
    "if (within) {"
    "  const key = /^scene-node=(.*)$/s.exec(within)?.[1];"
    "  let found;"
    "  try { found = key === undefined ? safe(document).querySelectorAll(within) : [scene.elements.get(key)?.deref()]; }"
    "  catch { return {code:'invalid_arguments', error:'Invalid selector in within'}; }"
    "  if (found.length && !found[0]) return {code:'stale_target', error:'Missing or stale target'};"
    "  if (!found.length) return {code:'operation_failed', error:'No element matches within'};"
    "  if (found.length > 1) return {code:'ambiguous_target', error:'Several elements match within'};"
    "  top = found[0];"
    "}"
    "const whole = scene.walk(top);"
    "let truncated = whole.cut;"
    "const clip = {x:0,y:0,w:innerWidth,h:innerHeight};"
    "for (const el of whole.list) {"
    "  const seen = scene.look(el);"
    "  if (!seen || (interactiveOnly && !seen.interactive) || (role && seen.role !== role)) continue;"
    "  if (selector) { try { if (!safe(el).matches(selector)) continue; } catch { return {error:'Invalid selector'}; } }"
    "  const {name, labelled:written} = scene.nameOf(el, whole), box = seen.box;"
    "  if (text && !name.includes(text)) continue;"
    "  if (rect && (box.x+box.w < rect.x || box.x > rect.x+rect.w || box.y+box.h < rect.y || box.y > rect.y+rect.h)) continue;"
    "  if (nodes.length >= maxNodes) { truncated = true; break; }"
    "  const id = nodes.length, state = scene.stateOf(el);"
    "  ids.set(el, id);"
    "  if (written) labelled.push(id);"
    // A host can have no row, as display:contents has no box. What is around it still holds its contents.
    "  let around = outside(el);"
    "  if (!safe(el).parentElement) while (around && !ids.has(around)) around = outside(around);"
    "  nodes.push({id, nodeKey:scene.keyOf(el), parent:ids.get(around) ?? -1, ...seen, name, clip,"
    "    paintOrder:id, occludedBy:null, ...(Object.keys(state).length && {state})});"
    "}"
    "return {documentId:scene.documentId,viewport:{width:innerWidth,height:innerHeight,dpr:devicePixelRatio||1}, nodes, labelled, truncated:truncated || !whole.steps};";

static BOOL Intersects(Object a, Object b) {
    double ax = [a[@"x"] doubleValue], ay = [a[@"y"] doubleValue], aw = [a[@"w"] doubleValue], ah = [a[@"h"] doubleValue];
    double bx = [b[@"x"] doubleValue], by = [b[@"y"] doubleValue], bw = [b[@"w"] doubleValue], bh = [b[@"h"] doubleValue];
    double ix = MAX(0.0, MIN(ax + aw, bx + bw) - MAX(ax, bx));
    double iy = MAX(0.0, MIN(ay + ah, by + bh) - MAX(ay, by));
    return ix > 1.0 && iy > 1.0;
}

static Object DiffFrames(Object from, Object to) {
    NSArray *oldNodes = from[@"nodes"] ?: @[], *newNodes = to[@"nodes"] ?: @[];
    NSMutableDictionary *oldMap = [NSMutableDictionary dictionary];
    NSMutableDictionary *newMap = [NSMutableDictionary dictionary];
    for (Object n in oldNodes) oldMap[n[@"nodeKey"]] = n;
    for (Object n in newNodes) newMap[n[@"nodeKey"]] = n;
    NSMutableArray *textChanged = [NSMutableArray array];
    NSMutableArray *added = [NSMutableArray array], *removed = [NSMutableArray array];
    NSMutableArray *moved = [NSMutableArray array], *resized = [NSMutableArray array];
    for (Object b in newNodes) {
        Object a = oldMap[b[@"nodeKey"]];
        if (!a) { [added addObject:b]; continue; }
        if (![a[@"name"] isEqual:b[@"name"]]) [textChanged addObject:b[@"nodeKey"]];
        Object ab = a[@"box"], bb = b[@"box"];
        double dx = [bb[@"x"] doubleValue] - [ab[@"x"] doubleValue];
        double dy = [bb[@"y"] doubleValue] - [ab[@"y"] doubleValue];
        double dw = [bb[@"w"] doubleValue] - [ab[@"w"] doubleValue];
        double dh = [bb[@"h"] doubleValue] - [ab[@"h"] doubleValue];
        if (fabs(dx) > 0.5 || fabs(dy) > 0.5) [moved addObject:@{@"node":b, @"dx":@(dx), @"dy":@(dy)}];
        if (fabs(dw) > 0.5 || fabs(dh) > 0.5) [resized addObject:@{@"node":b, @"dw":@(dw), @"dh":@(dh)}];
    }
    for (Object a in oldNodes) if (!newMap[a[@"nodeKey"]]) [removed addObject:a];
    return @{@"fromSceneId":from[@"sceneId"], @"toSceneId":to[@"sceneId"],
             @"capability":from[@"capability"] ?: @"wk_approx",
             @"added":added, @"removed":removed, @"moved":moved, @"resized":resized,
             @"textChanged":textChanged, @"changed":@((BOOL)(textChanged.count || added.count || removed.count || moved.count || resized.count))};
}

static Object AuditFrame(Object frame, Object args, BOOL walkTruncated) {
    // Like Scene, omitted checks mean all seven, so unsupported ones reach skippedChecks.
    NSArray *checks = [args[@"checks"] count] ? args[@"checks"]
        : @[@"overlap", @"clip", @"hit_target", @"contrast", @"orphan", @"occluded", @"cls"];
    NSSet *wanted = [NSSet setWithArray:checks];
    double minHit = args[@"minHitPx"] ? [args[@"minHitPx"] doubleValue] : 24.0;
    Object vp = frame[@"viewport"];
    double vw = [vp[@"width"] doubleValue], vh = [vp[@"height"] doubleValue];
    NSArray *nodes = frame[@"nodes"] ?: @[];
    NSMutableArray *issues = [NSMutableArray array];
    NSMutableArray *skipped = [NSMutableArray array];
    for (NSString *c in @[@"contrast", @"orphan", @"occluded", @"cls"]) {
        if ([wanted containsObject:c]) [skipped addObject:c];
    }
    for (NSUInteger i = 0; i < nodes.count && issues.count <= 512; i++) {
        Object n = nodes[i];
        Object b = n[@"box"];
        BOOL interactive = [n[@"interactive"] boolValue];
        if ([wanted containsObject:@"hit_target"] && interactive) {
            if ([b[@"w"] doubleValue] < minHit || [b[@"h"] doubleValue] < minHit) {
                [issues addObject:@{@"check":@"hit_target", @"nodeId":n[@"id"], @"name":n[@"name"], @"box":b}];
            }
        }
        if ([wanted containsObject:@"clip"] && ([b[@"x"] doubleValue] < -1 || [b[@"y"] doubleValue] < -1 ||
            [b[@"x"] doubleValue] + [b[@"w"] doubleValue] > vw + 1 ||
            [b[@"y"] doubleValue] + [b[@"h"] doubleValue] > vh + 1)) {
            [issues addObject:@{@"check":@"clip", @"nodeId":n[@"id"], @"name":n[@"name"], @"box":b}];
        }
        if ([wanted containsObject:@"overlap"] && interactive) {
            for (NSUInteger j = i + 1; j < nodes.count && issues.count <= 512; j++) {
                Object m = nodes[j];
                if (![m[@"interactive"] boolValue]) continue;
                if (!Intersects(b, m[@"box"])) continue;
                // A frame is a control, and so is what it holds however deep. Neither is on top of the other.
                NSInteger at = [m[@"parent"] integerValue];
                while (at > (NSInteger)i) at = [nodes[at][@"parent"] integerValue];
                if (at == (NSInteger)i) continue;
                [issues addObject:@{@"check":@"overlap", @"nodeId":n[@"id"], @"otherId":m[@"id"], @"box":b}];
            }
        }
    }
    BOOL truncated = issues.count > 512;
    if (truncated) [issues removeObjectsInRange:NSMakeRange(512,issues.count-512)];
    return @{@"sceneId":frame[@"sceneId"], @"tabId":frame[@"tabId"], @"truncated":@((BOOL)(truncated || walkTruncated)),
             @"capability":@"wk_approx", @"issues":issues, @"skippedChecks":skipped};
}

static NSArray *CompactRows(Object frame) {
    NSMutableSet *parents = [NSMutableSet set];
    for (Object node in frame[@"nodes"]) [parents addObject:node[@"parent"]];
    NSMutableArray *rows = [NSMutableArray array];
    for (Object node in frame[@"nodes"]) {
        Object b = node[@"box"];
        // Text gathered from descendants is already in their own rows.
        BOOL gathered = [parents containsObject:node[@"id"]] && ![frame[@"labelled"] containsObject:node[@"id"]];
        NSMutableDictionary *row = [@{@"nodeKey":node[@"nodeKey"], @"tag":node[@"tag"], @"role":node[@"role"],
            @"name":gathered && ![node[@"interactive"] boolValue] ? @"" : node[@"name"], @"interactive":node[@"interactive"], @"disabled":node[@"disabled"],
            @"box":@[b[@"x"],b[@"y"],b[@"w"],b[@"h"]]} mutableCopy];
        row[@"state"] = node[@"state"];
        [rows addObject:row];
    }
    return rows;
}

static Object ObserveWK(Object frame, Object before, NSUInteger limit) {
    NSArray *rows = CompactRows(frame);
    NSMutableDictionary *out = [@{@"tabId":frame[@"tabId"], @"sceneId":frame[@"sceneId"],
        @"documentId":frame[@"documentId"], @"capability":@"wk_approx", @"viewport":frame[@"viewport"]} mutableCopy];
    if (!before) {
        out[@"nodes"] = [rows subarrayWithRange:NSMakeRange(0,MIN(limit,rows.count))];
        out[@"truncated"] = @((BOOL)(rows.count > limit || [frame[@"truncated"] boolValue]));
        return out;
    }
    if (!before[@"complete"] || !frame[@"complete"] || ![before[@"tabId"] isEqual:frame[@"tabId"]] || ![before[@"documentId"] isEqual:frame[@"documentId"]])
        return Problem(@"unknown_scene",@"Expected a complete observation from this document");
    NSArray *oldRows = CompactRows(before);
    NSMutableDictionary *byKey = [NSMutableDictionary dictionary];
    for (Object old in oldRows) byKey[old[@"nodeKey"]] = old;
    NSMutableArray *added = [NSMutableArray array], *removed = [NSMutableArray array], *changed = [NSMutableArray array];
    NSUInteger total = 0;
    for (Object row in rows) {
        NSString *key = row[@"nodeKey"];
        Object old = byKey[key];
        [byKey removeObjectForKey:key];
        if ([row isEqual:old] || ++total > limit) continue;
        if (!old) { [added addObject:row]; continue; }
        NSMutableDictionary *patch = [@{@"nodeKey":key} mutableCopy];
        for (NSString *field in row) if (![row[field] isEqual:old[field]]) patch[field] = row[field];
        // An absent field reads as unchanged, so say when no state is left.
        if (old[@"state"] && !row[@"state"]) patch[@"state"] = @{};
        [changed addObject:patch];
    }
    for (Object old in oldRows) {
        NSString *key = old[@"nodeKey"];
        if (byKey[key] && ++total <= limit) [removed addObject:key];
    }
    [out addEntriesFromDictionary:@{@"fromSceneId":before[@"sceneId"], @"added":added,
        @"removed":removed, @"changed":changed, @"truncated":@((BOOL)(total > limit))}];
    return out;
}

static void QueryWK(DMRTab *tab, Object args, NSString *script, BOOL audit, Reply done) {
    BOOL compact = [args[@"compact"] boolValue] || args[@"sinceSceneId"];
    Object before = args[@"sinceSceneId"] ? wkScenes[args[@"sinceSceneId"]] : nil;
    if (args[@"sinceSceneId"] && !before) return done(Problem(@"unknown_scene",@"Previous WebKit frame expired"));
    NSUInteger limit = [args[@"maxNodes"] ?: @500 unsignedIntegerValue];
    NSMutableDictionary *query = [args mutableCopy];
    if (compact) query[@"maxNodes"] = @(MAX(limit,500));
    PageScript(tab, [@[script, WKSceneState, WKSceneScript] componentsJoinedByString:@""], query, YES, ^(Object res) {
        if (res[@"error"]) return done(res);
        if (DMRTabForKey(tab.key) != tab) return done(Problem(@"unknown_tab", @"Closed WebKit tab"));
        Object value = res[@"value"];
        if (value[@"error"]) return done(value[@"code"] ? value : Failure(value[@"error"]));
        NSString *sceneId = [NSString stringWithFormat:@"wk_%lu", (unsigned long)++wkFrameSeq];
        Object frame = @{
            @"sceneId": sceneId,
            @"tabId": tab.key,
            @"frameSeq": @(wkFrameSeq),
            @"clockMs": @(NSProcessInfo.processInfo.systemUptime * 1000.0),
            @"clockMode": @"live",
            @"viewport": value[@"viewport"],
            @"rasterized": @NO,
            @"capability": @"wk_approx",
            @"documentId": value[@"documentId"],
            @"nodes": value[@"nodes"],
            @"truncated": value[@"truncated"],
        };
        // A filtered, scoped or partial walk cannot prove that an element was
        // removed from a later frame. Only a complete one is the base of a patch.
        NSMutableDictionary *saved = [frame mutableCopy];
        saved[@"labelled"] = [NSSet setWithArray:value[@"labelled"]];
        if (![value[@"truncated"] boolValue] && !args[@"role"] && !args[@"selector"] &&
            !args[@"text"] && !args[@"rect"] && !args[@"within"] && ![args[@"interactiveOnly"] boolValue])
            saved[@"complete"] = @YES;
        Object result = compact ? ObserveWK(saved,before,limit) : frame;
        if (result[@"error"]) return done(result);
        RememberScene(saved);
        done(audit ? AuditFrame(frame, args, [value[@"truncated"] boolValue]) : result);
    });
}

void SceneCall(NSString *name, Object args, NSString *script, Reply done) {
    if ([name isEqual:@"scene_diff"]) {
        BOOL fromWK = [args[@"fromSceneId"] hasPrefix:@"wk_"];
        BOOL toWK = [args[@"toSceneId"] hasPrefix:@"wk_"];
        if (fromWK != toWK) return done(Problem(@"unsupported_backend", @"Cannot diff across backends"));
        if (!fromWK) return DispatchScene(name, args, done);
        if ([args[@"includePixels"] boolValue]) return done(Problem(@"unsupported_backend", @"Pixel diffs require Scene"));
        Object from = wkScenes[args[@"fromSceneId"]], to = wkScenes[args[@"toSceneId"]];
        if (!from || !to) return done(Problem(@"unknown_scene", @"Unknown sceneId"));
        return done(DiffFrames(from, to));
    }
    if (args[@"sceneId"]) {
        if ([args[@"sceneId"] hasPrefix:@"wk_"])
            return done(Problem(@"unsupported_backend", @"WebKit can only render its current viewport"));
        return DispatchScene(name, args, done);
    }
    NSString *key = args[@"tabId"] ?: @"default";
    DMRTab *tab = DMRTabForKey(key);
    if (!tab) {
        return DispatchScene(name, args, done);
    }
    if ([@[@"tab_fork", @"clock_step", @"scene_timeline", @"scene_seek", @"scene_experiment", @"scene_motion", @"scene_export"] containsObject:name]) {
        return done(Problem(@"unsupported_backend", [NSString stringWithFormat:@"%@ requires backend='scene'", name]));
    }
    if (!(done = OnPage(tab,done))) return;
    tab.running = done = Deadline(15,done);
    if ([name isEqual:@"scene_query"]) return QueryWK(tab, args, script, NO, done);
    if ([name isEqual:@"scene_audit"]) return QueryWK(tab, args, script, YES, done);
    if ([name isEqual:@"scene_render"]) {
        if ([args[@"format"] isEqual:@"iosurface"]) {
            return done(Problem(@"unsupported_backend", @"IOSurface output requires backend='scene'"));
        }
        if ([args[@"marks"] boolValue])
            return done(Problem(@"unsupported_backend", @"Use preview_snapshot for WebKit marks"));
        return Perceive(tab, @"preview_capture", args, @"", ^(Object shot) {
            if (shot[@"error"]) return done(shot);
            NSMutableDictionary *out = [shot mutableCopy];
            out[@"capability"] = @"wk_approx";
            out[@"tabId"] = tab.key;
            done(out);
        });
    }
    done(Failure(@"Unsupported scene operation"));
}
