# Browser-like HTTP: public PDF pilot

The optional transport remains off by default. This exploratory check found **no observed
benefit (one valid pair)**: ordinary/curl returned a Cloudflare challenge in both arms;
the other baseline timed out and was ineligible for a product retry.

Declared before dispatch, the panel was the two eligible public development ACM PDF
cases, wall-077 and wall-078. The transport code was the merged PR16 implementation
(commit 6df1602908540b48d5e57b8a1123dc0528e886f4), with the normal policy gate,
admitted redirect loop and existing PDF parser. No cookies, browser profiles, open
copies, paid fallback, login or held-out cases were used.

| Case | Ordinary HTTP | Browser-like HTTP | Required passages |
|---|---|---|---|
| wall-077, reciprocal-rank-fusion paper | Eight-second timeout | Not attempted: no detected bot response | No successful read |
| wall-078, Spanner paper | 403 HTML Cloudflare challenge, 0.510 s | 403 HTML Cloudflare challenge, 0.081 s | 0/4 in both |

Three calls were made, sequentially, with 60 seconds between completed calls. Dispatch
started at 02:14 UTC on November 18 (November 17 locally), over 15 minutes after the
previous ACM benchmark call. Each transport had an eight-second active budget. Any
429 or Retry-After would have stopped the host queue; neither appeared. There was no
retry of the timed-out invocation. The faster challenge response is not a performance
win: neither arm obtained PDF content.

This one-host sample cannot measure broad recovery. The local transport tests establish
HTTP/2, compression/body bounds, proxy routing, cancellation, policy/pacing, rate-limit
stops and normal CLI/MCP integration; those functional results are separate from live
usefulness. The pilot supplies no reason to enable the transport by default.

Local reproducibility artifacts: `out/shipping/curl-live-PROTOCOL.md`,
`out/shipping/curl-live/manifest.json`, `results.jsonl` and response bodies. The manifest
hashes the source corpus and protocol. Third-party responses remain outside git.
