// Offline responses only. No request can fall through to a host transport.
(routes, scene) => {
  const base = location.href === 'about:blank' ? 'kit://app/' : location.href;
  const key = (url, method) => method.toUpperCase() + ' ' + new URL(url, base).href.split('#')[0];
  const queues = new Map();
  routes.forEach((route, index) => {
    const id = key(route.url, route.method || 'GET');
    if (!queues.has(id)) queues.set(id, []);
    queues.get(id).push({...route, index});
  });
  let request = 0;
  globalThis.fetch = async (input, init = {}) => {
    const signal = init.signal ?? input?.signal;
    if (signal?.aborted) throw signal.reason;
    const method = String(init.method ?? input?.method ?? 'GET').toUpperCase();
    const id = key(input?.url ?? input, method);
    const queue = queues.get(id);
    const route = queue?.length > 1 ? queue.shift() : queue?.[0];
    const sequence = ++request;
    const report = phase => {
      if (scene) globalThis.__dormerOps.push({op:'fixture', phase, sequence,
        route:route?.index ?? null, timeMs:performance.now(), status:phase==='complete' ? route.status ?? 200 : 0});
      else window.dispatchEvent(new Event('dormer-fetch-'+phase));
    };
    report('start');
    return new Promise((resolve, reject) => {
      let timer, settled = false;
      const finish = aborted => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        signal?.removeEventListener('abort', abort);
        if (aborted) {
          report('aborted');
          reject(signal.reason);
        } else if (!route || route.offline) {
          report(route ? 'offline' : 'unmatched');
          reject(new TypeError(route ? 'Offline' : 'No matching network fixture'));
        } else {
          report('complete');
          const body = method === 'HEAD' ? null : route.body ?? null;
          resolve(new Response(body, {status:route.status ?? 200}));
        }
      };
      const abort = () => finish(true);
      signal?.addEventListener('abort', abort, {once:true});
      if (route?.delayMs) timer=setTimeout(()=>finish(false),route.delayMs);
      else queueMicrotask(()=>finish(false));
    });
  };
}
