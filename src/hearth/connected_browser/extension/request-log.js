// A diagnostic record of the content requests one owned tab made, for the daemon's JSON
// output. Origin and path only (never the query, fragment, headers or bodies), and only
// for requests that owned-tab.js already tracks as content.
const LIMIT = 20;
const PATH_LIMIT = 512;
const FETCHED = new Set(['Fetch', 'XHR']);

export class RequestLog {
  constructor() {
    this.reset(0);
  }

  // Times are CDP monotonic seconds from the main document's request.
  reset(navigationStart) {
    this.navigationStart = navigationStart;
    this.entries = new Map();
    this.dropped = 0;
  }

  start(event, data) {
    if (this.entries.has(event.requestId)) return; // A redirect keeps its first start.
    let url;
    try { url = new URL(event.request.url); } catch { return; }
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return;
    if (this.entries.size >= LIMIT) {
      // A page loads its scripts and styles first; the requests that explain a late
      // result are the fetches it makes afterwards, so those displace the early ones.
      this.dropped++;
      if (!FETCHED.has(event.type)) return;
      const early = Array.from(this.entries).find(([, entry]) => !FETCHED.has(entry.type));
      if (!early) return;
      this.entries.delete(early[0]);
    }
    this.entries.set(event.requestId, {origin: url.origin, path: url.pathname.slice(0, PATH_LIMIT),
      method: String(event.request.method).slice(0, 16), type: event.type, data,
      start: event.timestamp});
  }

  update(requestId, change) {
    const entry = this.entries.get(requestId);
    if (entry) this.entries.set(requestId, {...entry, ...change});
  }

  // Requests that owned-tab.js stops tracking as content leave the record too.
  forget(requestId) {
    this.entries.delete(requestId);
  }

  report(endedBy, settled) {
    const ms = time => (time === undefined || !this.navigationStart ? null
      : Math.max(0, Math.round((time - this.navigationStart) * 1000)));
    return {ended_by: endedBy, settled, requests_dropped: this.dropped,
      requests: Array.from(this.entries.values(), entry => ({origin: entry.origin,
        path: entry.path, method: entry.method, type: entry.type, data: entry.data,
        status: Number.isInteger(entry.status) ? entry.status : null,
        failed: entry.failed === true, start_ms: ms(entry.start), end_ms: ms(entry.end)}))};
  }
}
