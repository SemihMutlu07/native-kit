import { DormerError, Session } from '../lib/index.mjs';

const session = new Session();
try {
  await session.call('preview_open', {url: 'about:blank'});
  const stop = new AbortController();
  // Linux ignores a cancel, so there this ends with timeout.
  const slow = session.call('preview_evaluate',
    {expression: 'new Promise(done => setTimeout(done, 60000))', timeoutMs: 1000}, {signal: stop.signal});
  stop.abort();
  await slow.catch(error => {
    if (!(error instanceof DormerError)) throw error;
    console.log(error.code);
  });
  const {events} = await session.call('preview_events');
  for (const {type} of events) console.log(type);
} finally {
  await session.close();
}
