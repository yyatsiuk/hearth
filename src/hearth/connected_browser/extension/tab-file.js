// A main-document answer that is a file: its bytes go to hearth and Chrome never gets them,
// so it neither shows nor downloads the file. Only a daemon that asks (`files`) gets one.

// The types hearth reads from bytes (engine/direct/resources.py). Everything else, such as an
// archive, a program, a picture or a video, is refused by its header alone.
const READ = [
  /^text\/(?!html$|event-stream$)/,
  /^(?!image\/)[^/]+\/[^/]+\+(?:json|xml|csv)$/,
  /^application\/(?:pdf|x-pdf|json|xml|(?:x-)?csv|(?:x-)?yaml|javascript|rtf|epub\+zip|msword)$/,
  /^application\/vnd\.(?:ms-(?:excel|word|powerpoint)|oasis\.opendocument|openxmlformats-officedocument)\b/,
];
// Types that only say "some bytes": the file's name decides.
const UNNAMED = /^(?:|(?:application|binary)\/(?:x-)?(?:octet-stream|binary|(?:force-)?download|zip|zip-compressed))$/;
const NAMES = /\.(?:pdf|csv|tsv|txt|md|json|xml|ya?ml|rtf|epub|ipynb|docx?|xlsx?|pptx?|od[tsp])$/i;
const PART_BYTES = 1024 * 1024; // Base64 of it stays far below one native message's limit.
const HEADERS = ['content-type', 'content-disposition', 'retry-after'];

function fileName(disposition, url) {
  const named = /filename\*?\s*=\s*(?:[\w-]+'[^']*')?"?([^";]+)/i.exec(disposition)?.[1];
  return (named ?? new URL(url).pathname).trim();
}

export function readsFile(mime, disposition, url) {
  if (mime === 'application/xhtml+xml') return false;
  return READ.some(type => type.test(mime)) ||
    (UNNAMED.test(mime) && NAMES.test(fileName(disposition, url)));
}

const byteCount = data => data.length / 4 * 3 - (data.endsWith('==') ? 2 : data.endsWith('=') ? 1 : 0);

// Chrome sends a part whose bytes are valid UTF-8 as text (devtools_stream_pipe.cc), also a
// PDF's; encoding it again gives the same bytes.
function base64(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 32768) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
  }
  return btoa(binary);
}

// True when the answer was handled here; false leaves the plain refusal to the caller.
export async function takeFile(tab, event, header, origin) {
  const status = event.responseStatusCode;
  const mime = (header('content-type') ?? '').split(';')[0].trim().toLowerCase();
  const readable = readsFile(mime, header('content-disposition') ?? '', event.request.url);
  // An error is reported as the error it is, whatever its type; only a readable body is taken.
  if (!tab.files || status < 200 || (status >= 300 && status < 400) || (!readable && status < 400)) {
    return false;
  }
  if (!tab.used.has(origin) || !await tab.granted(origin)) {
    tab.cancel('origin_not_granted', origin ?? undefined);
    return true;
  }
  if (tab.reason) return true;
  tab.file = true;
  const {id, port, files: {max_bytes: most}} = tab;
  const headers = {};
  for (const name of HEADERS) {
    const value = header(name);
    if (value !== undefined) headers[name] = value.slice(0, 1024);
  }
  const {url, urlFragment = ''} = event.request;
  port.postMessage({type: 'file_start', id, url: tab.url, http_status: status, headers,
    final_url: url + (url.includes('#') ? '' : urlFragment), body_taken: readable});
  // The daemon needs what is left of the time to read the file, as for a page's capture.
  const timer = setTimeout(() => tab.cancel('timeout'), tab.captureDeadline - Date.now());
  try {
    let size = 0;
    let sized = true;
    if (readable) {
      const length = Number(header('content-length'));
      // A packed file gives its packed size, and one sent in parts gives none.
      sized = header('content-length') !== undefined && !header('content-encoding');
      if (length > most) { tab.cancel('too_large'); return true; }
      // After this Chrome can only cancel the request, which closing the tab does.
      const {stream} = await tab.command('Fetch.takeResponseBodyAsStream',
        {requestId: event.requestId});
      for (let eof = false; !eof;) {
        const part = await tab.command('IO.read', {handle: stream, size: PART_BYTES});
        eof = part.eof;
        if (!part.data) continue;
        const data = part.base64Encoded ? part.data : base64(part.data);
        size += byteCount(data);
        if (size > most) { tab.cancel('too_large'); return true; }
        if (!await tab.granted(origin)) { tab.cancel('origin_not_granted', origin); return true; }
        if (tab.reason) return true;
        port.postMessage({type: 'file_part', id, data});
      }
      // A dropped connection ends the stream like a whole file, without an error or an event;
      // only the size tells. hearth says so when there is none.
      if (sized && length !== size) {
        tab.cancel('navigation_failed');
        return true;
      }
    }
    tab.fileEnd = {size, sized};
    tab.response = {status, headers: {}}; // For the window's line about the last read.
    tab.checkShown = false;
    tab.cancel('file_sent'); // Closes the tab; run() then reports the finished file.
  } finally {
    clearTimeout(timer);
  }
  return true;
}
