#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "dormer.h"
#ifdef __APPLE__
#include <dispatch/dispatch.h>
#endif

static void check(const char *name, const char *args, const char *expect) {
    uint8_t tiny[2] = {13, 42};
    size_t n = dormer_call((const uint8_t *)name, strlen(name), (const uint8_t *)args, strlen(args), tiny, sizeof tiny);
    assert(n > 2 && tiny[0] == 13 && tiny[1] == 42);
    uint8_t *bytes = calloc(n+1,1);
    assert(bytes && dormer_read(NULL,0) == n);
    assert(dormer_read(bytes,n-1) == n);
    for (size_t i=0; i<=n; ++i) assert(bytes[i] == 0);
    assert(dormer_read(bytes,n) == n && dormer_read(bytes,n) == 0);
    if (!strstr((char *)bytes,expect)) fprintf(stderr,"%s: %s\n",name,bytes);
    assert(strstr((char *)bytes,expect));
    free(bytes);
}
static void *away(void *result) {
    assert(blood_thread_enter() == 0);
    *(uint64_t *)result = dormer_shutdown();
    blood_thread_leave();
    return NULL;
}
static uint64_t shutdown_elsewhere(void) {
    uint64_t result = 7;
    pthread_t thread;
    assert(!pthread_create(&thread,NULL,away,&result) && !pthread_join(thread,NULL));
    return result;
}
#ifdef __APPLE__
static void inside(void *result) { *(uint64_t *)result = dormer_shutdown(); }
#endif
int main(int argc, char **argv) {
    assert(blood_thread_enter() == 0);
    assert(dormer_version() == 2);
    assert(dormer_shutdown() == 1 && dormer_shutdown() == 1);
    if (argc == 1) {
        for (int i = 0; i < 64; i++) {
            check("preview_open", "{\"url\":\"about:blank\",\"backend\":\"scene\",\"clock\":\"manual\"}", "\"backend\":\"scene\"");
            assert(!dormer_view((const uint8_t *)"default",7));
            check("preview_evaluate", "{\"expression\":\"setTimeout(() => globalThis.fired = 1, 50)\"}", "\"value\":");
            check("scene_query", "{}", "\"rasterized\":false");
            check("tab_fork", "{\"newTabId\":\"branch\"}", "\"forkedFrom\":\"default\"");
            check("clock_step", "{\"tabId\":\"branch\",\"mode\":\"manual\",\"deltaMs\":50}", "\"clockMs\":50");
            check("preview_evaluate", "{\"tabId\":\"branch\",\"expression\":\"globalThis.fired\"}", "\"value\":1");
            check("preview_evaluate", "{\"expression\":\"globalThis.fired\"}", "\"value\":null");
            check("preview_status", "{}", "\"clockMs\":0");
            check("preview_close", "{\"tabId\":\"branch\"}", "closed");
            check("preview_close", "{}", "closed");
        }
        check("preview_open", "{\"url\":\"about:blank\",\"backend\":\"scene\"}", "\"backend\":\"scene\"");
        check("tab_fork", "{\"newTabId\":\"branch\"}", "forkedFrom");
        assert(shutdown_elsewhere() == 0);
        check("preview_status", "{\"tabId\":\"branch\"}", "\"tabId\":\"branch\"");
        assert(dormer_shutdown() == 1 && dormer_shutdown() == 1);
        check("preview_status", "{\"tabId\":\"branch\"}", "unknown_tab");
        check("preview_open", "{\"url\":\"about:blank\",\"backend\":\"scene\"}", "\"backend\":\"scene\"");
        check("preview_close", "{}", "closed");
        blood_thread_leave();
        puts("Scene C ABI passed");
        return 0;
    }
    assert(argc == 3);
    const uint8_t request[] = "{\"v\":2,\"id\":\"test\",\"name\":\"preview_status\"}";
    uint8_t reply[512] = {0};
    size_t size = dormer_request(request, sizeof request - 1, reply, sizeof reply - 1);
    assert(size > 0 && size < sizeof reply);
    assert(strstr((char *)reply, "\"id\":\"test\"") && strstr((char *)reply, "unknown_tab"));
    // Nothing is in flight in a direct call. A cancel line has a defined answer all the same.
    const uint8_t cancel[] = "{\"v\":2,\"cancel\":7}", list[] = "{\"v\":2,\"name\":\"list\"}";
    assert(dormer_request(cancel, sizeof cancel - 1, reply, sizeof reply) == 2 && !memcmp(reply,"{}",2));
    assert(dormer_request(list, sizeof list - 1, NULL, 0) == dormer_call((const uint8_t *)"list",4,(const uint8_t *)"{}",2,NULL,0));
    check("list","{}","film_frames");
    check("media_probe",argv[1],"duration");
    check("preview_open",argv[2],"tabId");
    assert(dormer_view((const uint8_t *)"default",7));
    check("preview_evaluate","{\"expression\":\"6*7\"}","42");
    check("preview_capture","{}","image");
    check("preview_close","{}","closed");
    assert(!dormer_view((const uint8_t *)"default",7));
    check("preview_open",argv[2],"tabId");
    assert(shutdown_elsewhere() == 0);
#ifdef __APPLE__
    uint64_t during = 7;
    dispatch_async_f(dispatch_get_main_queue(),&during,inside);
    check("preview_evaluate","{\"expression\":\"new Promise(done => setTimeout(() => done(42), 200))\"}","42");
    assert(during == 0);
#endif
    check("preview_status","{}","\"tabId\"");
    assert(dormer_shutdown() == 1 && !dormer_view((const uint8_t *)"default",7));
    check("preview_status","{}","unknown_tab");
    assert(dormer_shutdown() == 1);
    uint8_t out[256];
    size_t n = dormer_call((const uint8_t *)"bogus",5,(const uint8_t *)"{}",2,out,sizeof out);
    assert(n && n < sizeof out);
    out[n] = 0;
    assert(strstr((char *)out,"error"));
    blood_thread_leave();
    puts("C ABI passed");
}
