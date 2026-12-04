// Loaded only by a disposable test worker. No tabs, timers, storage or extra native ports.
const buildId = value => typeof value === 'string' && (/^[a-f0-9]{64}$/.test(value) || value === 'legacy')
  ? value : null;

let emitTab;
export function traceOwnedTab(event, tab, reason, closing) {
  if (Number.isInteger(tab)) emitTab(event, {tab, reason, closing});
}

export function traceWorker(running, manifest) {
  const identity = {source:'worker', epoch_ms:performance.timeOrigin,
    running:buildId(running), manifest:buildId(manifest)};
  const emit = (event, fields = {}) => console.error('HEARTH_FIXTURE_EVENT ' +
    JSON.stringify({...identity, time:new Date().toISOString(), event, ...fields}));
  emitTab = emit;
  const runtime = chrome.runtime;
  let nextPort = 0;
  emit('worker_start');

  const connect = runtime.connectNative.bind(runtime);
  runtime.connectNative = (...args) => {
    const channel = connect(...args);
    const port = ++nextPort;
    emit('native_port_requested', {port});
    // Returning a Port does not establish a native connection. Chrome can report
    // onDisconnect before a host replies to the worker's greeting.
    const firstReply = () => {
      emit('native_port_reply', {port});
      channel.onMessage.removeListener(firstReply);
    };
    channel.onMessage.addListener(firstReply);
    let closed = false;
    const close = reason => {
      if (closed) return;
      closed = true;
      emit('native_port_disconnect', {port, reason});
    };
    // Chrome reports the other end closing; a caller closing its own Port gets no event.
    channel.onDisconnect.addListener(() => close(runtime.lastError ? 'native_error' : 'remote_disconnect'));
    const disconnect = channel.disconnect.bind(channel);
    channel.disconnect = () => {
      const result = disconnect();
      close('local_disconnect');
      return result;
    };
    return channel;
  };
  // reportPause uses the Promise form; the callback form is not used by the fixture worker.
  const send = runtime.sendNativeMessage.bind(runtime);
  runtime.sendNativeMessage = (...args) => {
    const result = send(...args);
    const port = ++nextPort;
    emit('one_shot_requested', {port});
    result.then(() => emit('one_shot_settled', {port, reason:'reply'}),
      () => emit('one_shot_settled', {port, reason:'failed'}));
    return result;
  };
  return {
    decision(staged, attempted, busy, ticket, loaded) {
      const reason = busy ? 'read_in_progress' : !ticket ? 'no_reload_ticket' :
        loaded ? 'already_loaded' : staged === attempted ? 'already_attempted' : 'new_build';
      emit('update_decision', {staged:buildId(staged), attempted:buildId(attempted), reason});
    },
    reload(staged, attempted) {
      // An update decision can await storage before reloading. Take the values from
      // the call site so another incoming message cannot replace its build or reason.
      emit('runtime_reload', {staged:buildId(staged), attempted:buildId(attempted), reason:'new_build'});
    },
    notice(staged, attempted, loaded) {
      const reason = !staged ? 'no_stage' : loaded ? 'confirmed' :
        staged === attempted ? 'unconfirmed' : 'pending';
      emit('update_notice', {staged:buildId(staged), attempted:buildId(attempted), reason});
    },
  };
}
